# Punchline — UML diagrams

All diagrams are Mermaid, so they render on GitHub and in VS Code (with a Mermaid preview extension).
They reflect the code as of 2026-12-02, including `ai-player-service` (LLM answers through Groq, random
votes) and the websocket `view` parameter. The design reasoning is in [findings.md](findings.md); the load
test that exercises this architecture is described in [loadtest/README.md](../../loadtest/README.md).

1. [Component diagram](#1-component-diagram) — services, gateway, Kafka topics, databases
2. [Deployment diagram](#2-deployment-diagram) — what runs where on DOKS
3. [Room state machine](#3-room-state-machine) — room-service's phases
4. [Sequence: one matchup end to end](#4-sequence-one-matchup-end-to-end) — answer → vote → tally → reveal
5. [Sequence: AI player lifecycle](#5-sequence-ai-player-lifecycle)
6. [Class diagram: key classes per service](#6-class-diagram-key-classes)
7. [Kafka topic map](#7-kafka-topic-map) — who produces and who consumes each topic

---

## 1. Component diagram

```mermaid
flowchart LR
    subgraph Clients
        WC["web-client<br/>(React SPA)"]
        AD["admin-dashboard<br/>(Plotly Dash)"]
    end

    GW["Gateway<br/>nginx locally / Gateway API in cloud<br/>/api/*, /ws, /admin, /"]

    subgraph Services
        AUTH["auth-service<br/>tokens + JWKS"]
        ROOM["room-service<br/>game state machine"]
        PROMPT["prompt-service<br/>prompt library"]
        INPUT["input-service<br/>answers + votes"]
        SCORE["scoring-service<br/>tallies votes"]
        LB["leaderboard-service<br/>rankings"]
        RT["realtime-service<br/>websocket hub"]
        STATS["stats-service<br/>usage stats"]
        AI["ai-player-service<br/>AI players"]
    end

    K[("Kafka<br/>7 topics")]

    subgraph MongoDB["MongoDB (one DB per service)"]
        DBA[(auth)]
        DBR[(room)]
        DBP[(prompt)]
        DBS[(scoring)]
        DBL[(leaderboard)]
        DBST[(stats)]
        DBAI[(ai)]
    end

    LLM["Groq API<br/>(LLM, free tier)"]

    WC --> GW
    AD --> AUTH
    AD --> STATS
    GW --> AUTH & ROOM & PROMPT & INPUT & SCORE & LB & RT & STATS

    ROOM -- "GET /internal/prompts/random" --> PROMPT
    RT -- "GET /internal/rooms/{code}/snapshot" --> ROOM
    ROOM -. "POST /internal/ai/players" .-> AI
    AI -. "POST /internal/auth/ai-token" .-> AUTH
    AI -. "POST /api/input/answers, votes" .-> INPUT
    AI -. "chat completions" .-> LLM
    STATS -- "GET /health (every 15 s)" --> Services

    AUTH --- DBA
    ROOM --- DBR
    PROMPT --- DBP
    SCORE --- DBS
    LB --- DBL
    STATS --- DBST
    AI --- DBAI

    ROOM <--> K
    INPUT <--> K
    SCORE <--> K
    LB <--> K
    RT <--> K
    PROMPT <--> K
    STATS <--> K
    AI <-.-> K
```

**Reading it:** solid arrows are synchronous HTTP; the Kafka edges are asynchronous events
(see diagram 7 for the per-topic detail). Every Python service also verifies JWTs locally
against auth-service's JWKS (fetched once and cached), which is omitted to keep the picture readable.

---

## 2. Deployment diagram

```mermaid
flowchart TB
    User(["Phones, host laptop, admin browser"])
    LBX["DigitalOcean Load Balancer"]

    subgraph DOKS["DOKS cluster — namespace punchline"]
        GWAPI["Gateway API (Cilium)"]
        subgraph Deployments
            AUTHD["auth-service ×1"]
            ROOMD["room-service ×1"]
            PROMPTD["prompt-service ×1"]
            INPUTD["input-service ×1–6 (HPA)"]
            SCORED["scoring-service ×1–6 (HPA)"]
            LBD["leaderboard-service ×1"]
            RTD["realtime-service ×2"]
            STATSD["stats-service ×1"]
            ADMIND["admin-dashboard ×1"]
            WEBD["web-client (nginx) ×1"]
            AID["ai-player-service ×1"]
        end
        KAFKA[("Kafka StatefulSet ×1<br/>KRaft, 5 GiB volume")]
        CFG["ConfigMap + punchline-secrets"]
        MS["metrics-server"]
    end

    ATLAS[("MongoDB Atlas M0")]
    GHCR["ghcr.io images"]
    ANTH["Groq API"]

    User --> LBX --> GWAPI --> Deployments
    Deployments --> KAFKA
    Deployments --> ATLAS
    AID -.-> ANTH
    GHCR -. "image pull" .-> Deployments
    CFG -. "envFrom" .-> Deployments
    MS -. "CPU metrics" .-> INPUTD & SCORED
```

---

## 3. Room state machine

Owned by `room-service` (`services/room-service/app/engine.py`). Every transition emits a
`game.events` message.

```mermaid
stateDiagram-v2
    [*] --> LOBBY: POST /api/rooms
    LOBBY --> ANSWERING: start (AI fill tops up players)
    LOBBY --> CLOSED: host closes / idle 30 min

    ANSWERING --> VOTING: all answers in, or answering_end timer<br/>(next matchup is scored and has voters)
    ANSWERING --> TALLYING: next matchup is forfeit/void<br/>(no vote held)

    VOTING --> TALLYING: all eligible voted, or voting_end timer<br/>(tally marker sent after 1 s grace)
    TALLYING --> MATCHUP_RESULT: matchup.result arrives,<br/>or result_timeout (15 s → 0 points)

    MATCHUP_RESULT --> VOTING: reveal_end, next matchup has a vote
    MATCHUP_RESULT --> TALLYING: reveal_end, next matchup is forfeit/void
    MATCHUP_RESULT --> ROUND_END: reveal_end, no matchups left

    ROUND_END --> ANSWERING: round_end_end, more rounds
    ROUND_END --> GAME_OVER: round_end_end, last round

    GAME_OVER --> ANSWERING: rematch (new game_id)
    GAME_OVER --> CLOSED: host closes / room_expire
    CLOSED --> [*]
```

---

## 4. Sequence: one matchup end to end

```mermaid
sequenceDiagram
    autonumber
    actor P as Player (author)
    actor V as Voter
    participant IN as input-service
    participant K as Kafka
    participant R as room-service
    participant S as scoring-service
    participant RT as realtime-service
    participant LB as leaderboard-service

    R->>K: game.events / prompts.assigned
    K-->>IN: (broadcast) cache matchups + deadline
    K-->>RT: (broadcast) push each player their prompts
    P->>IN: POST /api/input/answers
    IN->>IN: validate against in-memory cache
    IN->>K: answers.submitted
    IN-->>P: 202 Accepted
    K-->>R: store answer, close ANSWERING when all in
    R->>K: game.events / voting.opened (answers, eligible voters)
    K-->>RT: show vote buttons to eligible voters
    V->>IN: POST /api/input/votes
    IN->>K: votes.cast / vote.cast (key = room code)
    K-->>S: buffer vote in OpenMatchup
    K-->>R: count voter, close VOTING when all voted
    R->>K: game.events / voting.closed
    Note over R: 1 s grace
    R->>K: votes.cast / tally.requested (same partition, after every vote)
    K-->>S: compute points, save scoring.matchups
    S->>K: matchup.results + scores.updated
    K-->>R: add points to standings → MATCHUP_RESULT
    K-->>LB: $set game total
    R->>K: game.events / matchup.revealed (standings)
    K-->>RT: show reveal + live leaderboard
```

---

## 5. Sequence: AI player lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor H as Host
    participant R as room-service
    participant AI as ai-player-service
    participant A as auth-service
    participant K as Kafka
    participant LLM as Groq API
    participant IN as input-service

    H->>R: POST /api/rooms/{code}/start (ai_fill = minimum/full)
    loop for each missing seat
        R->>AI: POST /internal/ai/players {room_code, persona?}
        AI->>A: POST /internal/auth/ai-token {nickname, persona}
        A-->>AI: player token (sub = ai_..., is_ai = true)
        AI->>AI: register bot (room, persona, token)
        AI-->>R: {player_id, nickname, persona}
        R->>K: game.events / player.joined (is_ai = true)
    end

    K-->>AI: game.events / prompts.assigned
    loop each matchup an AI bot authors
        AI->>LLM: AnswerAgent: persona + prompt (reasoning_effort low)
        alt reply within 8 s
            LLM-->>AI: answer text, trimmed to 80 chars
        else empty reply, timeout, error or rate limit
            AI->>AI: one retry, then a canned answer for the persona
        end
        AI->>AI: human-like pause (3-12 s, before the deadline)
        AI->>IN: POST /api/input/answers (bot's own token)
    end

    K-->>AI: game.events / voting.opened
    Note over AI,LLM: Votes never call the LLM, so player answers never reach the model
    loop each AI bot in eligible_voters
        AI->>AI: RandomVoter picks A or B
        AI->>IN: POST /api/input/votes (bot's own token)
    end

    K-->>AI: game.events / room.closed (bots stay for rematches until then)
    AI->>AI: forget the room's bots
```

---

## 6. Class diagram (key classes)

Shows each service's main classes and the shared library they all build on. Existing names are taken
from the code.

```mermaid
classDiagram
    direction LR

    namespace punchline_common {
        class BaseServiceSettings
        class EventEnvelope {
            +event_id
            +event_type
            +room_code
            +game_id
            +room_seq
            +payload
            +new(type, payload, producer)
        }
        class EventProducer {
            +send(topic, event, key)
        }
        class EventConsumer {
            +on(event_type, handler)
            +group_id
        }
        class JWKSVerifier
        class CurrentUser {
            +id
            +nickname
            +role
            +is_ai
        }
        class ServiceClient {
            +get(path)
            +post(path, json)
        }
        class MetricsMiddleware
    }

    namespace room_service {
        class GameEngine {
            +create_room()
            +join()
            +start()
            +add_ai_player()
            +on_answer()
            +on_vote()
            +on_result()
            -_fill_with_ai()
            -_request_tally()
        }
        class RoomStore {
            +save(room)
            +save_game()
            +add_timer()
            +claim_timer()
        }
    }

    namespace input_service {
        class RoomCache {
            +apply(event)
            +get(code)
        }
        class CachedRoom {
            +matchups
            +eligible
            +voted
            +answer_deadline
        }
    }

    namespace scoring_service {
        class Tallier {
            +on_vote()
            +on_tally()
            +commit_offsets()
        }
        class OpenMatchup
        class MatchupRepository
    }

    namespace leaderboard_service {
        class LeaderboardRepository {
            +set_game_score()
            +record_game()
        }
    }

    namespace realtime_service {
        class Hub {
            +attach(conn, snapshot)
            +on_event(event)
            +personal_snapshot()
        }
        class RoomState
        class Conn
    }

    namespace ai_player_service {
        class AIPlayerRegistry {
            +choose_persona(room_code, requested)
            +add(room_code, player_id, ...)
            +bots_in(room_code)
            +remove_room(room_code)
        }
        class Persona {
            +id
            +nickname
            +style
        }
        class GameEventListener {
            +on_event(event)
            -_answer(bot, matchup)
            -_vote(bot, matchup)
        }
        class AnswerAgent {
            +answer(persona, prompt) str
        }
        class RandomVoter {
            +vote() slot
        }
        class LLMClient {
            +complete(system, user) str
            timeout 8s, 4 in flight
        }
        class InputClient {
            +submit_answer()
            +cast_vote()
        }
    }

    GameEngine --> RoomStore
    GameEngine --> EventProducer
    GameEngine --> ServiceClient : prompts / ai
    RoomCache *-- CachedRoom
    Tallier *-- OpenMatchup
    Tallier --> MatchupRepository
    Hub *-- RoomState
    RoomState *-- Conn
    AIPlayerRegistry *-- Persona
    GameEventListener --> AIPlayerRegistry
    GameEventListener --> AnswerAgent
    GameEventListener --> RandomVoter
    GameEventListener --> InputClient
    AnswerAgent --> LLMClient
    EventConsumer ..> EventEnvelope
    EventProducer ..> EventEnvelope
```

---

## 7. Kafka topic map

```mermaid
flowchart LR
    ROOM[room-service]
    INPUT[input-service]
    SCORE[scoring-service]
    LB[leaderboard-service]
    RT[realtime-service]
    PROMPT[prompt-service]
    STATS[stats-service]
    AI["ai-player-service"]
    ALL["every Python service"]

    GE{{game.events}}
    AS{{answers.submitted}}
    VC{{"votes.cast (12 partitions)"}}
    MR{{matchup.results}}
    SU{{scores.updated}}
    MQ{{metrics.requests}}

    ROOM --> GE
    INPUT --> AS
    INPUT --> VC
    ROOM -- "tally.requested" --> VC
    SCORE --> MR
    SCORE --> SU
    ALL --> MQ

    GE -- broadcast --> INPUT
    GE -- broadcast --> RT
    GE --> LB
    GE --> STATS
    GE -.-> AI

    AS --> ROOM
    AS -- broadcast --> INPUT
    AS -- broadcast --> RT

    VC --> SCORE
    VC --> ROOM
    VC -- broadcast --> INPUT
    VC -- broadcast --> RT

    MR --> ROOM
    MR --> PROMPT
    MR -- broadcast --> RT

    SU --> LB
    MQ --> STATS
```

Note that `scores.updated` has exactly one consumer (leaderboard-service), and room-service
already sums the same points into its own standings from `matchup.results`. That duplication is
one of the inputs to the consolidation analysis in [findings.md](findings.md).

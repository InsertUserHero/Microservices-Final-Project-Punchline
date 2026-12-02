# Punchline: AI agents and service consolidation

*Analysis written 2026-11-30; the diagrams are in [uml-diagrams.md](uml-diagrams.md).*

> **Update 2026-12-01:** ai-player-service is now built (`services/ai-player-service`). Two decisions
> differ from the analysis below: AI votes are **random** (no LLM), and the LLM provider is
> **Groq's free tier** (`openai/gpt-oss-20b`) called over its OpenAI-compatible HTTP API, instead of
> Claude Haiku. Groq retired `llama-3.1-8b-instant` for free-tier accounts in August 2026. The
> Claude code sketch in 1.3 is kept for reference only.

## Summary

- **AI players are mostly wired up already.** auth-service mints AI tokens, room-service calls
  `POST /internal/ai/players` for `ai_fill` and "Add AI player", the web client shows the AI
  controls and BOT badges, and the local gateway already routes `/api/ai`. What's left is the
  `ai-player-service` itself (about 300–400 lines), its deployment wiring, and an Anthropic API key.
- **Recommended design:** an event-driven bot that reads `game.events`, makes **one structured
  Claude call per answer**, and **votes at random**. It acts through the same public APIs a human
  uses. No tool-use loop or hosted agent is needed. Keep `claude-haiku-5-5`, which is already in
  `.env`. A full 8-player game with 6 bots costs well under a cent. Because the LLM never sees
  what players typed, there is essentially no prompt-injection surface.
- **Consolidation:** inputs and voting are **already one service** (input-service). The overlap you
  noticed is real, but most of it is deliberate: input-service keeps a read-only copy of room state
  so it can scale out. The one merge clearly worth doing is **leaderboard-service into
  scoring-service**, which is already item 3 on the design doc's cut list. It also removes a
  duplicated score calculation. I recommend **not** merging input or scoring into room-service.

---

## Part 1: Adding AI agents

### 1.1 What already exists

| Piece | Where | Status |
|---|---|---|
| AI player tokens (`is_ai: true`, persona, 6-hour TTL) | `services/auth-service/app/routes.py:98`, `tokens.py:94` | Built and tested |
| Room-service calls the AI service on start and on "Add AI player" | `services/room-service/app/engine.py:308-342` | Built; switched off while `AI_URL` is empty |
| The contract room-service expects | `POST /internal/ai/players {room_code, persona?}` → `{player_id, nickname, persona}` | Defined by the caller |
| Service token for ai-player-service | `SERVICE_TOKEN_AI_PLAYER` in `.env`, minted by `scripts/mint_tokens.py` | Present |
| `LLM_API_KEY`, `LLM_MODEL=claude-haiku-5-5` | `.env`, `.env.example`, `deploy/cloud.env.example` | Key is blank |
| Local gateway route `/api/ai` | `deploy/local/gateway.conf:30` | Present |
| Cloud gateway route | `deploy/k8s/gateway.yaml:44-46` | Commented out |
| Web client: `ai_fill` selector, "Add an AI player" button, BOT badges | `services/web-client/src/App.jsx:269-283` | Built |
| Leaderboard `include_ai`, stats AI share, `ai-player-svc` lag group | leaderboard, stats-service | Built |

### 1.2 Recommended approach: LLM answers, random votes

An AI player makes two kinds of decision:

- **Answer (LLM):** "Here's the prompt and your persona. Write one funny answer of 80 characters or
  fewer."
- **Vote (random):** pick A or B with `random.choice`. The LLM is not involved.

Random voting is a deliberate choice, for two reasons:

- **Prompt injection is effectively gone.** Voting is the only step where text players typed would
  reach the model. With random votes, the LLM only ever sees the prompt text (from the admin-curated
  prompt library) and the bot's own persona. No player-controlled text goes into a model call.
- **Fairness.** An LLM judge would carry a consistent taste, for example favouring a certain style
  of joke or other AI-written answers. In a room filled with bots, that taste would decide most
  matchups. Random AI votes add noise but no bias, so humans' votes decide which answers win.

Writing an answer needs no multi-step reasoning, tools, or memory. So the right tool is the
**Messages API with structured output** (`client.messages.parse()` with a Pydantic model), called
from ordinary Python event handlers. I considered and rejected two heavier options:

| Option | Why not |
|---|---|
| Tool-use agent loop (the model calls `submit_answer` / `cast_vote` tools) | 2–3× the latency and tokens, and nothing to gain because the code already knows what to do next. You could add it later as a stretch "more agentic" variant. |
| Managed Agents (hosted agent with a sandbox) | Session per bot, container start-up time, and billed runtime. Far too slow and expensive against 20-second vote timers. |

This still clearly meets the **agent-based microservice** bullet. Each AI player has its own
identity (its own JWT), observes the game through events, decides on its own, and acts only through
the same public, access-controlled APIs as a human (`/api/input/answers`, `/api/input/votes`). It
also meets the **machine learning** bullet, because an LLM writes every AI answer. (If anyone asks
why the AI doesn't judge, the reasons above make a good paragraph for the report.)

**Model:** keep `claude-haiku-5-5` from `.env`. It is the fastest and cheapest current model
($0.10 / $0.50 per million input / output tokens), and a joke one-liner doesn't need more. Rough cost
for an 8-player room with 6 AI players over 3 rounds: about 36 answer calls (6 bots × 2 prompts ×
3 rounds), at around 500 input and 50 output tokens each. That comes to roughly $0.003 per game. Effort (`output_config.effort`) is the
latency knob to measure. Haiku 5.5 defaults to `medium`, and `low` should be enough here.

### 1.3 The service at a glance

Port 8008, prefix `/api/ai`, built with `build_service_app()` like every other service. See
diagram 5 (sequence) and diagram 6 (classes) in [uml-diagrams.md](uml-diagrams.md).

```
services/ai-player-service/
  app/
    main.py        create_app(): settings, consumer on game.events (group ai-player-svc)
    personas.py    6–8 personas: id, nickname pool, style text ("Dad Jokes", "Chaos Gremlin", ...)
    registry.py    AIPlayerRegistry: bots per room {player_id, nickname, persona, token}
    llm.py         LLMClient: AsyncAnthropic, 8 s timeout, returns None on any failure
    agents.py      AnswerAgent (prompt building + Pydantic output model), RandomVoter
    listener.py    GameEventListener: prompts.assigned / voting.opened / player.left / game.over
    routes.py      /internal/ai/players (POST, DELETE), /api/ai/personas, /api/ai/admin/stats
  tests/test_ai.py
  requirements.txt  (+ anthropic)
```

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/internal/ai/players` | Service | Pick a persona, get a token from auth-service, register the bot, return `{player_id, nickname, persona}` |
| DELETE | `/internal/ai/players/{id}` | Service | Forget a bot |
| GET | `/api/ai/personas` | Player | Persona list, so the lobby can offer a choice |
| GET | `/api/ai/admin/stats` | Admin | Calls, LLM latency, fallbacks, AI win rate (optional; for the dashboard) |

| `game.events` type | What the AI service does |
|---|---|
| `prompts.assigned` | For each matchup where `player_a` or `player_b` is one of its bots: AnswerAgent, then `POST /api/input/answers` with that bot's token |
| `voting.opened` | For each bot in `eligible_voters`: pick A or B at random, then `POST /api/input/votes`. The answer text in the event is never read. |
| `game.started` | Remember `family_friendly` for the room |
| `player.left` (kicked AI) | Remove the bot |
| `game.over` / `room.closed` | Drop the room's bots (keep them across a rematch until `room.closed`) |

Sketch of the core call, for orientation only (not wired in):

```python
from anthropic import AsyncAnthropic
from pydantic import BaseModel

class Answer(BaseModel):
    answer: str

client = AsyncAnthropic(api_key=settings.llm_api_key, timeout=8.0, max_retries=0)

async def write_answer(persona, prompt_text: str, family_friendly: bool) -> str:
    resp = await client.messages.parse(
        model=settings.llm_model,            # claude-haiku-5-5
        max_tokens=1024,
        system=(f"You are {persona.nickname}, a party-game player. Style: {persona.style}. "
                "Write ONE short, funny answer to the prompt. At most 80 characters."
                + (" Keep it family friendly." if family_friendly else "")),
        messages=[{"role": "user", "content": f"<prompt>{prompt_text}</prompt>"}],
        output_format=Answer,
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise LLMUnavailable
    return " ".join(resp.parsed_output.answer.split())[:80]
```

Every caller wraps this so that a timeout, API error or refusal falls back to a canned answer for
the persona. Votes never touch the LLM, so they can't fail that way. A game never stalls on the
LLM, as the design doc requires.

### 1.4 Problems I found in the code that the implementation has to handle

1. **The join call happens inside room-service's room lock, with a 10-second timeout**
   (`engine.py:319-329`, `main.py:43`). `POST /internal/ai/players` must stay fast: mint the token,
   register the bot, and return. **Never call the LLM there.** "Full" fill makes 6 of these calls
   back to back while the host waits for the game to start.
2. **Bots are lost on restart unless they're stored.** Each AI token has a random `sub`
   (`tokens.py:95`), so a restarted ai-player-service can't recreate the same player. Store each bot
   (room, player_id, nickname, persona, token, expiry) in a small `ai.bots` MongoDB collection (one
   write per bot) and reload on startup. Otherwise AI players go silent mid-game after a pod restart.
   That's survivable because the timers forfeit them, but it looks bad in a demo.
3. **Race with input-service's cache.** input-service learns about matchups from the same
   `prompts.assigned` event the AI service reacts to. If a bot posts first, it gets a
   404 `ROOM_NOT_FOUND` or a 403. LLM latency usually hides this, but a canned fallback is instant.
   Add a human-like random delay (answers about 3–15 s, votes about 2–8 s, always ending before the
   deadline) and retry 404/403 two or three times with a short back-off. The delay also stops bots
   from always answering first, which gives them away.
4. **Prompt injection: handled by random voting.** `voting.opened` carries human-written answers,
   but the AI service ignores them, so no player text reaches the model. The only inputs to the LLM
   are the prompt text (from prompt-service, which only admins can edit) and the persona (your own
   code). Two cheap habits keep it that way: wrap the prompt in `<prompt>` tags as in the sketch,
   and never add player nicknames or answers to the model input later.
   *Side effect to expect:* with 1 human and 7 bots, most votes are coin flips, so results in
   all-bot rooms are close to random. That's the fairness trade-off you chose, and it's fine for the
   demo.
5. **Answer limits.** input-service rejects answers over 80 characters (`routes.py:22`). Trim and
   collapse whitespace before sending, as in the sketch, rather than relying on the schema.
6. **Consumer start position.** Use the group `ai-player-svc` (stats already watches it) starting
   at `latest`, and skip any event whose deadline has already passed. That way a restart doesn't
   replay old prompts.
7. **Load test:** keep `ai_fill: off` in load-test rooms, as the design doc already says.

### 1.5 Setup checklist

**Accounts and secrets**
1. Create an Anthropic Console account, add billing or credits, and create an API key.
2. Local: put the key in `.env` as `LLM_API_KEY` (already listed, currently blank). Cloud: add it
   to the `punchline-secrets` Secret (and `deploy/cloud.env.example` documents it already).
3. Make sure `SERVICE_TOKEN_AI_PLAYER` is fresh (`python scripts/mint_tokens.py`).

**Local (docker-compose)**

4. Add an `ai-player-service` block (port `8008:8000`, `SERVICE_NAME`, `MONGODB_DB: ai`,
   `AUTH_URL`, `INPUT_URL`, `SERVICE_TOKEN: ${SERVICE_TOKEN_AI_PLAYER}`, `LLM_API_KEY`, `LLM_MODEL`).
5. Set room-service's `AI_URL` to `http://ai-player-service:8000` (it reads `${AI_URL:-}` today).
6. Add `ai-player-service=http://ai-player-service:8000` to stats-service's `SERVICE_URLS`.

**Cloud (DOKS)**

7. Add `deploy/k8s/services/ai-player-service.yaml` (same template as the others, 1 replica) and
   list it in `kustomization.yaml`.
8. Uncomment the `/api/ai` route in `deploy/k8s/gateway.yaml`.
9. Add `AI_URL` for room-service and the new stats URL to the ConfigMap. Add the image to
   `build-push.ps1`.

**Tests**

10. Unit: a `FakeLLM` (fixed answers, plus a mode that times out) covers the canned-answer
    fallback, persona choice, bot registration and the event handlers. Seed `random` in tests so
    votes are predictable, and assert the vote handler never calls the LLM.
11. End to end: extend `tests/e2e/test_full_game.py` so `ai_fill=minimum` with one human bot plays
    a full game and `ai_fill=full` fills to 8. The design doc already lists this.
12. Resilience: a blank `LLM_API_KEY` must still finish a game using canned answers.

---

## Part 2: Should services be combined?

### 2.1 Where the overlap actually is

You named inputs, voting and scoring. Here's how they map today:

| Concern | Who does it | Overlap? |
|---|---|---|
| Accept answers | input-service | No. Answers and votes are **already one service**. |
| Accept votes | input-service | (same) |
| Count votes to close voting early | room-service (voter set) | Yes, with scoring, which also buffers every vote |
| Turn votes into points | scoring-service | |
| Per-game running totals | room-service (standings from `matchup.results`), scoring (`GameTotals` → `scores.updated`), leaderboard (`game_scores`) | **Computed three times** |
| Finished-game record | room-service (`room.games`), leaderboard (`player_totals` from `game.over`) | Partial |
| Copy of room state (players, matchups, deadlines) | room (authoritative), input (`RoomCache`), realtime (`RoomState`) | Three copies, but deliberate |

The three copies of room state are a deliberate **read-model** pattern: room-service owns the
state, and the others rebuild what they need from `game.events`. That's what lets input-service
validate a vote with no database read and no HTTP call, and scale to 6 pods. The **score
duplication**, though, isn't buying anything. `scores.updated` has exactly one consumer
(leaderboard), and the web client's live board comes from room-service's standings on the websocket.

### 2.2 Merge options and verdicts

| Option | Verdict | Reasoning |
|---|---|---|
| **A. Leaderboard into scoring** | **Do it, if time allows** | Already cut-list item 3. Leaderboard is a 145-line consumer of data scoring produces. Its writes are idempotent (`$set` totals, unique `games_done` insert), so it is safe in scoring's 1–6 pod consumer group. Keep the `/api/leaderboard/*` URLs by pointing the gateway route at scoring-service. You lose a deployment and a hop, and nothing the report depends on. One test needs updating: `tests/e2e/test_full_game.py:120` expects that route under the service name `leaderboard-service` in the usage stats. |
| A+. Also drop `scores.updated` and `game_scores` | Optional, with A | All-time totals only need `game.over`, which already carries final standings. Removes a topic and a duplicated calculation. `tests/e2e/test_full_game.py:94` reads `/api/leaderboard/games/{game_id}`, so that endpoint must still work, served from the `game.over` standings instead of `game_scores`. |
| B. Input into room | **Don't** | It would delete `RoomCache` and the replay-on-startup logic. But room-service is a single replica (in-memory locks and timers), so the busiest endpoint could no longer scale. That ends the HPA and load-test story (latency with 1, 2 and 4 replicas), which is a large part of the performance report. |
| C. Scoring into room | **Don't (for this project)** | In a production app at this size this would be the simplest design: room already sees every vote, so it could tally them itself and drop the tally marker and offset tracking. But it removes the 12-partition work-sharing experiment and the "two consumer patterns" story. Worth one honest paragraph in the post mortem. |
| D. Input and scoring into one "vote service" | **Don't** | They consume Kafka in opposite ways (broadcast, every pod reads everything, versus a work-sharing group). Combining them makes both harder to reason about and to scale. |
| E. Prompt into room | Optional, low value | Room-service is its only caller, but it has its own data, admin CRUD and stats. The merge saves little and bloats the most critical service. |
| F. Stats and admin-dashboard | No | Different runtimes (FastAPI versus Dash/Flask), and stats-service *is* the required admin usage-statistics endpoint. |
| G. Realtime into anything | No | It is the only stateful websocket holder and runs a fixed 2 replicas. That isolation is the point. |

**Result:** 8 backend services today, plus ai-player-service, makes 9. After A it's 8, each with a
one-sentence reason to exist. The assignment rewards well-justified boundaries, not a high count.

### 2.3 Recommended order, given the December 8 deadline

1. **Build ai-player-service first.** It alone carries the machine-learning and agent bullets.
2. **Then, only if there's slack before the load test,** do merge A (and A+ if you want). Do it
   before the Locust runs so the performance numbers describe the final topology.
3. **Leave B, C and D alone.** Put the reasoning above into the report's "Why these boundaries"
   and post-mortem sections. Explaining a deliberate trade-off scores better than quietly removing it.

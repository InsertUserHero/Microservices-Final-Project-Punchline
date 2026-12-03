# Punchline

A real-time party game built as Python microservices: two players answer the same funny prompt, everyone else votes, and points land on a live leaderboard. A host screen shows the game on a projector, up to 8 players play on their phones, and everyone after that joins the audience and votes. AI players, whose answers an LLM writes, can fill empty seats. It runs on DigitalOcean Kubernetes, with Kafka carrying the game's event flow, MongoDB Atlas (free tier) for storage, and a Plotly Dash admin dashboard. A Locust load test measures how the vote path scales.

More documentation:

| Document | What it covers |
| --- | --- |
| [Final report (Word)](Microservices%20Final%20Project%20Report%20-%20completed.docx) | Project report: description, requirements, snapshots, performance report, feedback (see [Report and presentation](#report-and-presentation)) |
| [Final presentation (PowerPoint)](Microservices%20Final%20Project%20Presentation%20-%20updated.pptx) | The in-class presentation slides |
| [CLOUD_SETUP.md](CLOUD_SETUP.md) | Deploying to DigitalOcean and tearing it down |
| [loadtest/README.md](loadtest/README.md) | Running the load test locally and in the cloud, and charting the results |
| [docs/analysis/Punchline-Services.pdf](docs/analysis/Punchline-Services.pdf) | Every service: what it does, its endpoints, Kafka topics and MongoDB collections |
| [docs/analysis/uml-diagrams.md](docs/analysis/uml-diagrams.md) | UML diagrams: components, deployment, state machine, sequences, classes, Kafka topics |
| [docs/analysis/findings.md](docs/analysis/findings.md) | Design analysis: AI agents and whether to combine services |

## Report and presentation

The project report and the in-class presentation are in the root of the repository:

- **[Final report](Microservices%20Final%20Project%20Report%20-%20completed.docx)** (Word): what Punchline is, how it meets the minimum and additional requirements, snapshots of the app, the performance report with the load-test results and graphs, and project feedback.
- **[Final presentation](Microservices%20Final%20Project%20Presentation%20-%20updated.pptx)** (PowerPoint): the problem and motivation, a tour of the app and the admin dashboard, the architecture and how the services connect, the technology used, load-test results, and what was learned.

GitHub can't preview Word or PowerPoint files in the browser: use **Download** (or "View raw") to open them.

## Build status

| Component | Status |
| --- | --- |
| `libs/punchline-common` (auth, metrics middleware, Kafka, events, MongoDB, errors, logging, service client) | Done |
| auth, room, prompt, input, scoring, leaderboard, realtime, stats services | Done |
| web client (player, audience and host screens; accounts, my previous games, leaderboard) | Done |
| admin dashboard: login, Overview and Endpoints pages | Done |
| Local stack with a gateway that mirrors the cloud routes | Done |
| Kubernetes manifests, Gateway, HPA (input, scoring), deploy and teardown scripts | Done; deployed and run on DigitalOcean (DOKS) |
| ai-player-service (LLM answers via Groq, random votes) | Done; unit and end-to-end tests pass, deployed in the cloud |
| Locust load test (`loadtest/`: simulated rooms with websockets, step runner, charts) | Done; four cloud runs completed (see [Load testing](#load-testing)) |

## How it fits together

```
phones / host screen / dashboard
            |
   gateway  (local: nginx on :8080, cloud: Gateway API + DigitalOcean LB)
            |
 auth  room  prompt  input  scoring  leaderboard  realtime  stats  ai-player  admin-dashboard  web-client
            \______________ Kafka (7 topics) ______________/
                              |
                 MongoDB (local container / Atlas M0)
```

- **room-service** owns game state and drives the state machine (LOBBY, ANSWERING, VOTING, TALLYING, MATCHUP_RESULT, ROUND_END, GAME_OVER). Every transition is a `game.events` message. Timers are stored in MongoDB, so a restart resumes every game.
- **input-service** validates answers and votes from an in-memory cache rebuilt from Kafka, then publishes them. It has no database, so the vote path never spends the free Atlas tier's operation budget.
- **scoring-service** buffers votes per matchup and tallies when room-service's `tally.requested` marker arrives on the same `votes.cast` partition. Offsets are committed only past fully tallied matchups, so a crash loses no votes.
- **realtime-service** pushes room events to websockets. Any pod can serve any player: a new socket gets a fresh snapshot from room-service. Each socket says which screen it is (`view=host` or `view=player`), so one signed-in account can host on a laptop and play on a phone.
- **ai-player-service** runs the AI players. room-service asks it for a bot (the `ai_fill` setting or "Add an AI player"); it gets the bot a player token from auth-service, follows `game.events`, and answers and votes through input-service's public API like any player. An LLM (Groq's free tier, `openai/gpt-oss-20b` by default) writes each answer in the bot's persona; votes are random, so text other players typed never reaches the model. Without an API key, or if the LLM is slow or fails, bots use canned answers, so a game never waits on it.
- **stats-service** turns the `metrics.requests` events that every service publishes into per-endpoint statistics (count, req/s, 4xx, 5xx, p50/p95/p99 from latency histograms).

## Repository layout

```
libs/punchline-common/      shared library used by every Python service
services/
  Dockerfile.python         one image template for all Python services
  <name>-service/           app/, tests/, requirements.txt (auth, room, prompt, input, scoring,
                            leaderboard, realtime, stats, ai-player)
  admin-dashboard/          Dash app (own Dockerfile, gunicorn)
  web-client/               React + Vite (own Dockerfile, nginx)
deploy/
  k8s/                      namespace, configmap, kafka, gateway, services/, kustomization.yaml
  local/gateway.conf        local gateway routes (same paths as the cloud Gateway)
  scripts/                  build-push.ps1, cloud-up.ps1, cloud-down.ps1
  cloud.env.example         template for secrets/cloud.env
scripts/                    create_topics.sh, gen_keys.py, mint_tokens.py, run-tests.ps1
tests/e2e/                  bots that play full games; AI-player and resilience tests
loadtest/                   Locust load test: locustfile.py, run-steps.ps1, analyze.py (results/ is git-ignored)
docs/analysis/              services reference PDF, UML diagrams, design analysis
docker-compose.yml          full local stack
Microservices Final Project Report - completed.docx, ... Presentation - updated.pptx
                            final report (Word) and presentation (PowerPoint)
```

## Local development

Needs Docker Desktop and Python 3.12+ (Node 20+ only if you work on the web client outside Docker).

1. One-time setup: a virtualenv, the signing key, the env file and the service tokens:

   ```powershell
   python -m venv .venv
   ```

   ```powershell
   .venv\Scripts\python -m pip install -e libs/punchline-common pytest bcrypt websockets
   ```

   ```powershell
   .venv\Scripts\python scripts/gen_keys.py
   ```

   ```powershell
   Copy-Item .env.example .env
   ```

   ```powershell
   .venv\Scripts\python scripts/mint_tokens.py
   ```

   For LLM-written AI answers, create a free Groq key at https://console.groq.com/keys and set `LLM_API_KEY` in `.env`. Check it (prints one answer per persona, marked `llm` or `canned`):

   ```powershell
   cd services/ai-player-service; ..\..\.venv\Scripts\python -m app.llm "The worst thing to hear from your dentist"; cd ../..
   ```

2. Start everything (about 15 containers):

   ```powershell
   docker compose up -d --build
   ```

3. Seed prompts and create an admin (once; MongoDB keeps them in a Docker volume):

   ```powershell
   docker compose exec prompt-service python -m app.seed
   ```

   ```powershell
   docker compose exec auth-service python -m app.cli create-admin admin localpass123
   ```

4. Play: open http://localhost:8080 and choose **Host a new game on this screen**. Join from other browser tabs (each guest tab is its own player) or from your phone on the same network at `http://<your-computer-ip>:8080`. If you are signed in to an account, every tab plays as that account: you can host in one tab and play in another as yourself. The dashboard is at http://localhost:8080/admin/.

For web-client hot reload, run `npm install` and `npm run dev` in `services/web-client` and open http://localhost:5173 (it forwards API calls to the gateway on :8080).

## Deploying to the cloud

Full steps (accounts, MongoDB Atlas, secrets, registry login, teardown) are in [CLOUD_SETUP.md](CLOUD_SETUP.md). In short, once `secrets/cloud.env` is filled in and Docker is logged in to ghcr.io:

```powershell
./deploy/scripts/cloud-up.ps1 -GhcrOwner <your-github-username>
```

It creates the DigitalOcean Kubernetes cluster, builds and pushes every image, deploys Kafka and all services, and prints the public IP. Seed the prompts and create an admin once (CLOUD_SETUP.md step 7). Tear everything down with:

```powershell
./deploy/scripts/cloud-down.ps1
```

## AI players

The host fills empty seats with AI players from the lobby: **AI players: Fill to 3 players** or **Fill to 8 players** (the `ai_fill` setting, applied when the game starts), or **Add an AI player** for one at a time. AI players answer, vote and score like anyone else and carry a BOT badge.

- **Answers come from an LLM.** ai-player-service sends the prompt and the bot's persona to Groq's free tier (`openai/gpt-oss-20b`). The six personas are Dad Jokes, Chaos Gremlin, Deadpan, Drama Queen, Wholesome and Tech Bro. Answers arrive in about 0.3 s and are trimmed to the 80-character limit. Bots wait a human-like 3-12 s before submitting.
- **Votes are random, on purpose.** The model never sees what other players typed, so there is no prompt-injection path, and AI votes add no bias of their own: human votes decide which answers win.
- **It never blocks a game.** With no `LLM_API_KEY`, or when Groq is slow, rate-limited or returns nothing, a bot submits a canned answer for its persona.
- **Free-tier limits:** 8,000 tokens per minute and 1,000 requests per day on this model. A full 8-player game uses about 40 requests. `GET /api/ai/admin/stats` (admin) shows LLM calls, failures, rate limits, latency and LLM vs canned answers.
- **Configuration** (environment): `LLM_API_KEY`, `LLM_MODEL` (default `openai/gpt-oss-20b`), `LLM_BASE_URL` (any OpenAI-compatible API; default Groq), `LLM_REASONING_EFFORT` (default `low`; empty for models without reasoning).

## Load testing

`loadtest/` holds a Locust load test. Each simulated room is a host and 8 players with their own tokens and websockets, answering and voting as soon as each phase opens. It measures the HTTP latency of `POST /api/input/answers` and `/votes`, and the end-to-end Kafka pipeline (voting closed to result on screen). `run-steps.ps1` runs one configuration in load steps (40 to 320 players) and saves CSV and HTML results. `analyze.py` turns every run into p95-latency charts and a summary table for the report.

```powershell
.venv\Scripts\python -m pip install -r loadtest\requirements.txt
```

```powershell
./loadtest/run-steps.ps1 -Target http://localhost:8080 -Run local-smoke -Rooms 1,3 -StepSeconds 40 -Workers 2
```

The four cloud runs (1, 2 and 4 fixed replicas, then the autoscaler) and the kubectl commands for each are in [loadtest/README.md](loadtest/README.md).

**Results from the DigitalOcean runs** (2 nodes, 40 to 320 simulated players):

- Answer and vote p95 latency stayed at roughly 80-210 ms in every run, up to 320 players. input-service peaked at about 180m of its 250m CPU limit with one pod, so adding replicas changed little.
- With the autoscaler (run D), input-service scaled from 1 to 6 pods and scoring-service from 1 to 2 as load grew, with at most 3 failed requests in any step.
- End-to-end latency (voting closed to result on screen) was about 0.7-0.9 s at 160 players regardless of replica count. The bottleneck is room-service: a single replica that writes every state change to the free MongoDB Atlas tier, so creating, joining and starting rooms slowed to 1-3 s under load. Scaling further would need a paid database tier or rooms split across several room-service replicas.

## Tests

```powershell
./scripts/run-tests.ps1
```

```powershell
./scripts/run-tests.ps1 -E2E -Resilience
```

| Suite | What it covers |
| --- | --- |
| Unit and API tests (no Docker) | Every service's endpoints, including 401/403/409/410 cases; the state machine with timers, forfeits and restart; scoring math; safe offset commits; histogram percentiles; websocket messages per role (including a host who also plays); AI players: personas, LLM and canned answers, random votes that never call the LLM, deadline handling, retries, and the Groq client's failure modes |
| `tests/e2e/test_full_game.py` | Bots play a full 3-round game with an audience through the gateway. Every matchup's points are checked against the rules, scoring and leaderboard totals must match, and the usage stats must list every service's routes. Also checks the dashboard login. |
| `tests/e2e/test_ai_players.py` | `ai_fill: minimum` tops one human up to 3 players and the AI players answer every prompt (all matchups scored, answers within 80 characters); `ai_fill: full` seats 8 with unique nicknames |
| `tests/e2e/test_resilience.py` | Restart room-service mid-game (timers resume); start a fresh input-service mid-game (it replays Kafka); kill scoring-service mid-vote (no votes lost) |

## Usage statistics (the admin endpoint)

Every HTTP request to every service, and every websocket connect and close, is timed by the shared `MetricsMiddleware` and published to the `metrics.requests` Kafka topic with its route template (for example `/api/rooms/{code}/join`), status, latency and caller role. stats-service aggregates these. `GET /api/stats/endpoints?window=1h` (admin only) returns per service and route: count, req/s, 4xx, 5xx, p50, p95 and p99 latency. The dashboard's Endpoints page shows the same table with a latency chart.

## API

All endpoints are reached through the gateway: `http://localhost:8080` locally, `http://<cluster-ip>` in the cloud. Each service serves under `/api/<name>/` and has interactive OpenAPI docs at `/api/<name>/docs` (for example http://localhost:8080/api/rooms/docs).

- **Authentication:** send `Authorization: Bearer <access_token>` (get a token from `/api/auth/guest`, `/login` or `/register`). Tokens are RS256 JWTs signed by auth-service; every service verifies them locally against the JWKS.
- **Auth levels:** **Public** (no token); **Player** (any valid token: guest, registered or AI; admins pass too); **Host** (a player whose id is the room's `host_id`); **Admin** (`role: admin`); **Service** (`role: service`).
- **Internal routes** (`/internal/...`) are service-to-service only: the gateway never routes them, and they also require a service token.
- **Errors** always have one shape: `{"error": {"code": "ALREADY_VOTED", "message": "...", "request_id": "..."}}`. Common statuses: 401 missing or invalid token, 403 wrong role or not allowed, 404 not found, 409 conflict, 410 too late, 422 invalid body, 502 another service is unreachable.

### auth-service (`/api/auth`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| POST | `/api/auth/register` | Public | `{username (3-20 letters, digits, _), password (8+ chars)}` | 201 `{access_token, refresh_token, expires_in, user}`; 409 `USERNAME_TAKEN` |
| POST | `/api/auth/login` | Public | `{username, password}` | `{access_token, refresh_token, expires_in, user}`; 401 `INVALID_CREDENTIALS` |
| POST | `/api/auth/guest` | Public | `{nickname (1-16 chars)}` | `{access_token, expires_in, user_id}`: a 2-hour guest token; nothing is stored |
| POST | `/api/auth/refresh` | Public | `{refresh_token}` | `{access_token, expires_in}` (picks up role changes) |
| GET | `/api/auth/me` | Player | - | The caller: `{id, username, nickname, role, is_guest, is_ai}` |
| GET | `/api/auth/.well-known/jwks.json` | Public | - | The public signing key (JWKS) other services use to verify tokens |
| GET | `/api/auth/admin/users` | Admin | `?page=1&size=20` | `{items: [user], page, size, total}` |
| PATCH | `/api/auth/admin/users/{user_id}/role` | Admin | `{role: "player" or "admin"}` | The updated user |
| POST | `/internal/auth/ai-token` | Service | `{nickname, persona}` | A player token with `is_ai: true` for an AI player |

### room-service (`/api/rooms`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| POST | `/api/rooms` | Player | Optional settings: `{rounds (1-5), answer_seconds (5-180), vote_seconds (3-60), reveal_seconds, round_end_seconds, ai_fill ("off", "minimum" or "full"), family_friendly, pack}` | 201 `{room_code, host_id, settings}`; the caller becomes the host (a screen, not a player) |
| GET | `/api/rooms/{code}` | Player | - | Public snapshot: phase, round, players, audience count, deadline, current matchup, standings |
| POST | `/api/rooms/{code}/join` | Player | - | `{role, player_id, nickname}`: `player` in the lobby while under 8 players, otherwise `audience` |
| POST | `/api/rooms/{code}/leave` | Player | - | 204 |
| PATCH | `/api/rooms/{code}/settings` | Host | Any of the settings above | `{settings}`; only between games (409 otherwise) |
| POST | `/api/rooms/{code}/start` | Host | - | `{game_id}`. Tops up with AI players per `ai_fill`, then starts; needs 3+ players |
| POST | `/api/rooms/{code}/rematch` | Host | - | `{game_id}`: a new game with the same players, after game over |
| POST | `/api/rooms/{code}/skip` | Host | - | 204; ends the current timer now |
| POST | `/api/rooms/{code}/kick/{player_id}` | Host | - | 204; removes a player (human or AI), who cannot rejoin |
| POST | `/api/rooms/{code}/ai-players` | Host | Optional `{persona}` | 201 `{id, nickname, is_ai}`; adds one AI player in the lobby |
| POST | `/api/rooms/{code}/close` | Host | - | 204; closes the room before or after a game and disconnects everyone |
| GET | `/api/rooms/{code}/my-prompts` | Player | - | `{prompts: [{matchup_id, prompt_text, answered}]}` for this round |
| GET | `/api/rooms/history/me` | Player | `?limit=20` | `{games}`: the caller's finished games, newest first |
| GET | `/api/rooms/history/{game_id}` | Player | - | One finished game with every prompt, answer, author, vote and score; 403 unless you played in it (or are an admin) |
| GET | `/api/rooms/admin/active` | Admin | - | `{rooms}`: live rooms and their phases |
| GET | `/api/rooms/admin/games` | Admin | `?page=1&size=20` | `{items, page, size, total}`: finished games |
| GET | `/internal/rooms/{code}/snapshot` | Service | - | Full snapshot (authors, eligible voters, audience) for realtime-service |

### prompt-service (`/api/prompts`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| GET | `/api/prompts/packs` | Player | - | `{packs: [{name, prompt_count, family_friendly_count}]}` |
| GET | `/api/prompts` | Admin | `?q=&pack=&active=&page=1&size=20` | Paged search of the prompt library, with stats (times used, sweeps, closest vote) |
| POST | `/api/prompts` | Admin | `{text (5-200 chars), pack, tags, family_friendly}` | 201 the new prompt |
| GET | `/api/prompts/{prompt_id}` | Admin | - | One prompt |
| PUT | `/api/prompts/{prompt_id}` | Admin | Any of `{text, pack, tags, family_friendly, active}` | The updated prompt |
| DELETE | `/api/prompts/{prompt_id}` | Admin | - | Soft delete: the prompt stops being drawn but keeps its stats |
| GET | `/internal/prompts/random` | Service | `?count=&pack=&family_friendly=&exclude=id1,id2` | Random prompts for a round, skipping ones the room has seen |

### input-service (`/api/input`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| POST | `/api/input/answers` | Player | `{room_code, matchup_id, text (1-80 chars)}` | 202 `{status: "accepted"}`; 403 `NOT_YOUR_MATCHUP`; 409 `ALREADY_ANSWERED`; 410 `ANSWERING_CLOSED`; 404 no game in that room |
| POST | `/api/input/votes` | Player | `{room_code, matchup_id, answer_slot: "A" or "B"}` | 202 `{status: "accepted"}`; 403 `OWN_MATCHUP` or `NOT_IN_ROOM`; 409 `ALREADY_VOTED`; 410 `VOTING_CLOSED` |
| GET | `/api/input/answers/{room_code}/status` | Host | - | `{players: [{player_id, answered, total}]}` (no answer text) |
| GET | `/api/input/votes/{matchup_id}/count` | Host | - | `{matchup_id, votes, eligible}` |

### scoring-service (`/api/scoring`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| GET | `/api/scoring/matchups/{matchup_id}` | Player | - | One matchup's result: `{votes {A, B}, points {A, B}, authors, sweep, status, winner_id, ...}` |
| GET | `/api/scoring/games/{game_id}/matchups` | Player | - | `{game_id, matchups}`: every result of a game |

### leaderboard-service (`/api/leaderboard`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| GET | `/api/leaderboard/games/{game_id}` | Player | - | `{game_id, players: [{player_id, nickname, total, rank}]}` |
| GET | `/api/leaderboard/alltime` | Public | `?limit=20&include_ai=false&registered_only=false` | `{players: [{player_id, nickname, games_played, wins, total_points, rank}]}`; `registered_only=true` leaves out guests and AI players |
| GET | `/api/leaderboard/players/{player_id}` | Player | - | One player's all-time totals and rank |

### realtime-service (`/ws`, `/api/realtime`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| WS | `/ws/rooms/{code}?token=<jwt>&view=host\|player` | Player (host, player or audience of the room) | Join over REST first. `view` says which screen this is, so one account can host and play | A live stream of JSON messages (below). Close codes: 4401 bad token, 4403 not in the room, 4404 no such room, 4409 kicked, 4410 room closed |
| GET | `/api/realtime/admin/connections` | Admin | - | Open sockets per room on this pod |

Every websocket message is `{type, seq, data}`. `seq` increases with each game event, so clients ignore stale messages. Types: `snapshot` (on every connect: phase, players, your role, your prompts, standings), `player_joined`, `player_left`, `settings_changed`, `game_started`, `round_started`, `your_prompts` (players only, their own prompts), `answer_progress`, `answering_closed`, `voting_opened` (prompt, both answers, `can_vote` for you), `vote_progress`, `voting_closed`, `matchup_result`, `leaderboard`, `round_ended`, `game_over`, `room_closed`, `kicked`, and `ping` (reply `{"type": "pong"}`).

### stats-service (`/api/stats`, all Admin)

This is the required administrative usage-statistics endpoint (see [Usage statistics](#usage-statistics-the-admin-endpoint)).

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| GET | `/api/stats/endpoints` | Admin | `?window=1h` (`m`, `h` or `d`) | Per service and route: count, req/s, 4xx, 5xx, p50, p95, p99 and max latency |
| GET | `/api/stats/endpoints/{service}` | Admin | `?window=1h` | The same, for one service |
| GET | `/api/stats/timeseries` | Admin | `?service=&route=&window=1h` | Requests and latency per minute, for charts |
| GET | `/api/stats/services` | Admin | - | Each service up or down (from health probes) and its active pods |
| GET | `/api/stats/games` | Admin | `?window=7d` | Games, players, audience, average length and AI share |
| GET | `/api/stats/live` | Admin | - | Active rooms, open sockets, req/s, 4xx and 5xx rates, events/s |
| GET | `/api/stats/kafka` | Admin | - | Messages per minute by topic and lag by consumer group |

### ai-player-service (`/api/ai`)

| Method | Path | Auth | Input | Returns |
| --- | --- | --- | --- | --- |
| GET | `/api/ai/personas` | Player | - | `{personas: [{id, name, description}]}` (Dad Jokes, Chaos Gremlin, Deadpan, Drama Queen, Wholesome, Tech Bro) |
| GET | `/api/ai/admin/stats` | Admin | - | Model, LLM calls, failures, empty replies, rate limits and latency; LLM vs canned answers; answers and votes submitted; active bots |
| POST | `/internal/ai/players` | Service | `{room_code, persona?}` | 201 `{player_id, nickname, persona}`; called by room-service to add an AI player |
| DELETE | `/internal/ai/players/{player_id}` | Service | - | 204; forget a bot |

### admin-dashboard (`/admin`) and web-client (`/`)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| GET, POST | `/admin/login` | Public | Sign-in form (admin accounts only) |
| GET | `/admin/` | Admin session | Overview: rooms, sockets, request rate, 4xx/5xx rates, service health, request-rate chart |
| GET | `/admin/endpoints` | Admin session | Per-endpoint statistics table with a latency chart for the selected route |
| GET | `/admin/logout` | Admin session | Sign out |
| GET | `/` | Public | The game (React single-page app): home, host screen, player and audience phones |

Every Python service also has `GET /health` (liveness) and `GET /ready` (Kafka, MongoDB and its own checks), used by Kubernetes probes and by stats-service. The gateway does not route them.

### Use case 1: a guest joins a room and votes

```powershell
$t = (Invoke-RestMethod -Method Post http://localhost:8080/api/auth/guest -ContentType application/json -Body '{"nickname":"Sam"}').access_token
```

```powershell
Invoke-RestMethod -Method Post http://localhost:8080/api/rooms/QKZT/join -Headers @{ Authorization = "Bearer $t" }
```

```powershell
Invoke-RestMethod -Method Post http://localhost:8080/api/input/votes -Headers @{ Authorization = "Bearer $t" } -ContentType application/json -Body '{"room_code":"QKZT","matchup_id":"g_7f3k9q-r2-m3","answer_slot":"A"}'
```

The vote returns `202 {"status": "accepted"}`; the result arrives over the websocket as `matchup_result`.

### Use case 2: a host starts a game against AI players

```powershell
$h = @{ Authorization = "Bearer " + (Invoke-RestMethod -Method Post http://localhost:8080/api/auth/guest -ContentType application/json -Body '{"nickname":"Host"}').access_token }
```

```powershell
$room = Invoke-RestMethod -Method Post http://localhost:8080/api/rooms -Headers $h -ContentType application/json -Body '{"rounds":1,"ai_fill":"minimum"}'
```

Have one player join `$room.room_code` (use case 1), then start. The room is topped up to 3 players with AI players:

```powershell
Invoke-RestMethod -Method Post "http://localhost:8080/api/rooms/$($room.room_code)/start" -Headers $h
```

```powershell
(Invoke-RestMethod "http://localhost:8080/api/rooms/$($room.room_code)" -Headers $h).players
```

### Use case 3: an admin reads the usage statistics

```powershell
$a = @{ Authorization = "Bearer " + (Invoke-RestMethod -Method Post http://localhost:8080/api/auth/login -ContentType application/json -Body '{"username":"admin","password":"localpass123"}').access_token }
```

```powershell
(Invoke-RestMethod "http://localhost:8080/api/stats/endpoints?window=1h" -Headers $a) | ConvertTo-Json -Depth 4
```

Without the admin token, the same request returns 401 (no token) or 403 (not an admin).

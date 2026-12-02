# Punchline

A real-time party game built as Python microservices: two players answer the same funny prompt, everyone else votes, and points land on a live leaderboard. A host screen shows the game on a projector, up to 8 players play on their phones, and everyone after that joins the audience and votes. It runs on DigitalOcean Kubernetes, with Kafka carrying the game's event flow, MongoDB Atlas (free tier) for storage, and a Plotly Dash admin dashboard.

Cloud setup and teardown: [CLOUD_SETUP.md](CLOUD_SETUP.md).

## Build status

| Component | Status |
| --- | --- |
| `libs/punchline-common` (auth, metrics middleware, Kafka, events, MongoDB, errors, logging, service client) | Done |
| auth, room, prompt, input, scoring, leaderboard, realtime, stats services | Done |
| web client (player, audience and host screens; accounts, my previous games, leaderboard) | Done |
| admin dashboard: login, Overview and Endpoints pages | Done |
| Local stack with a gateway that mirrors the cloud routes | Done |
| Kubernetes manifests, Gateway, HPA (input, scoring), deploy and teardown scripts | Done, not yet run in the cloud |
| ai-player-service (LLM answers via Groq, random votes) | Done locally (unit and end-to-end tests pass); not yet deployed to the cloud |
| Dashboard Pods and Kafka pages, Locust load test | Planned for December 6-7 |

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
- **realtime-service** pushes room events to websockets. Any pod can serve any player: a new socket gets a fresh snapshot from room-service.
- **ai-player-service** runs the AI players. room-service asks it for a bot (the `ai_fill` setting or "Add an AI player"); it gets the bot a player token from auth-service, follows `game.events`, and answers and votes through input-service's public API like any player. An LLM (Groq's free tier, `openai/gpt-oss-20b` by default) writes each answer in the bot's persona; votes are random, so text other players typed never reaches the model. Without an API key, or if the LLM is slow or fails, bots use canned answers, so a game never waits on it.
- **stats-service** turns the `metrics.requests` events that every service publishes into per-endpoint statistics (count, req/s, 4xx, 5xx, p50/p95/p99 from latency histograms).

## Repository layout

```
libs/punchline-common/      shared library used by every Python service
services/
  Dockerfile.python         one image template for all Python services
  <name>-service/           app/, tests/, requirements.txt
  admin-dashboard/          Dash app (own Dockerfile, gunicorn)
  web-client/               React + Vite (own Dockerfile, nginx)
deploy/
  k8s/                      namespace, configmap, kafka, gateway, services/, kustomization.yaml
  local/gateway.conf        local gateway routes (same paths as the cloud Gateway)
  scripts/                  build-push.ps1, cloud-up.ps1, cloud-down.ps1
  cloud.env.example         template for secrets/cloud.env
scripts/                    create_topics.sh, gen_keys.py, mint_tokens.py, run-tests.ps1
tests/e2e/                  bots that play full games; resilience tests
docker-compose.yml          full local stack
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

4. Play: open http://localhost:8080 and choose **Host a new game on this screen**. Join from other browser tabs (each tab is its own player) or from your phone on the same network at `http://<your-computer-ip>:8080`. The dashboard is at http://localhost:8080/admin/.

For web-client hot reload, run `npm install` and `npm run dev` in `services/web-client` and open http://localhost:5173 (it forwards API calls to the gateway on :8080).

## Tests

```powershell
./scripts/run-tests.ps1
```

```powershell
./scripts/run-tests.ps1 -E2E -Resilience
```

| Suite | What it covers |
| --- | --- |
| Unit and API tests (no Docker) | Every service's endpoints, including 401/403/409/410 cases; the state machine with timers, forfeits and restart; scoring math; safe offset commits; histogram percentiles; websocket messages per role |
| `tests/e2e/test_full_game.py` | Bots play a full 3-round game with an audience through the gateway. Every matchup's points are checked against the rules, scoring and leaderboard totals must match, and the usage stats must list every service's routes. Also checks the dashboard login. |
| `tests/e2e/test_ai_players.py` | `ai_fill: minimum` tops one human up to 3 players and the AI players answer every prompt (all matchups scored, answers within 80 characters); `ai_fill: full` seats 8 with unique nicknames |
| `tests/e2e/test_resilience.py` | Restart room-service mid-game (timers resume); start a fresh input-service mid-game (it replays Kafka); kill scoring-service mid-vote (no votes lost) |

## Usage statistics (the admin endpoint)

Every HTTP request to every service, and every websocket connect and close, is timed by the shared `MetricsMiddleware` and published to the `metrics.requests` Kafka topic with its route template (for example `/api/rooms/{code}/join`), status, latency and caller role. stats-service aggregates these. `GET /api/stats/endpoints?window=1h` (admin only) returns per service and route: count, req/s, 4xx, 5xx, p50, p95 and p99 latency. The dashboard's Endpoints page shows the same table with a latency chart.

## API

Every service serves under `/api/<name>/` and has interactive docs at `/api/<name>/docs`. Errors always look like `{"error": {"code", "message", "request_id"}}`.

Auth levels: **Public**; **Player** (any valid token: guest, registered or AI); **Host** (the player who created the room); **Admin** (`role: admin`); **Service** (`role: service`, internal routes only, never routed by the Gateway).

| Service | Method | Path | Auth | Purpose |
| --- | --- | --- | --- | --- |
| auth | POST | `/api/auth/register`, `/login`, `/guest`, `/refresh` | Public | Accounts and tokens |
| auth | GET | `/api/auth/me` | Player | Current user |
| auth | GET | `/api/auth/.well-known/jwks.json` | Public | Public key for local token checks |
| auth | GET / PATCH | `/api/auth/admin/users`, `/admin/users/{id}/role` | Admin | Manage users |
| auth | POST | `/internal/auth/ai-token` | Service | Token for an AI player |
| room | POST | `/api/rooms` | Player | Create a room (caller becomes host) |
| room | GET | `/api/rooms/{code}` | Player | Room snapshot |
| room | POST | `/api/rooms/{code}/join`, `/leave` | Player | Join as player (lobby, under 8) or audience |
| room | PATCH | `/api/rooms/{code}/settings` | Host | Rounds, timers, `ai_fill` (off, minimum, full), family friendly |
| room | POST | `/api/rooms/{code}/start`, `/rematch`, `/skip`, `/kick/{id}`, `/ai-players` | Host | Run the game |
| room | GET | `/api/rooms/{code}/my-prompts` | Player | This player's prompts |
| room | GET | `/api/rooms/admin/active`, `/admin/games` | Admin | Live rooms, finished games |
| room | GET | `/api/rooms/history/me`, `/history/{game_id}` | Player | The caller's finished games; one game with every prompt, answer and score (players in that game only) |
| room | GET | `/internal/rooms/{code}/snapshot` | Service | Full snapshot for realtime-service |
| prompt | GET | `/api/prompts/packs` | Player | Prompt packs |
| prompt | GET / POST / PUT / DELETE | `/api/prompts`, `/api/prompts/{id}` | Admin | Manage prompts |
| prompt | GET | `/internal/prompts/random` | Service | Draw prompts for a round |
| input | POST | `/api/input/answers` | Player | 202; 403 not yours; 409 already answered; 410 time is up |
| input | POST | `/api/input/votes` | Player | 202; 403 author or not in room; 409 already voted; 410 closed |
| input | GET | `/api/input/answers/{code}/status`, `/votes/{matchup_id}/count` | Host | Progress |
| scoring | GET | `/api/scoring/matchups/{id}`, `/games/{game_id}/matchups` | Player | Results |
| leaderboard | GET | `/api/leaderboard/games/{game_id}`, `/players/{id}` | Player | Game board, player totals |
| leaderboard | GET | `/api/leaderboard/alltime?registered_only=true` | Public | All-time top players (`registered_only` leaves out guests) |
| realtime | WS | `/ws/rooms/{code}?token=<jwt>` | Player | Live game stream (join over REST first) |
| realtime | GET | `/api/realtime/admin/connections` | Admin | Open sockets on this pod |
| stats | GET | `/api/stats/endpoints`, `/endpoints/{service}`, `/timeseries`, `/services`, `/games`, `/live`, `/kafka` | Admin | Usage statistics and analytics |
| ai-player | GET | `/api/ai/personas` | Player | AI personas (Dad Jokes, Chaos Gremlin, ...) |
| ai-player | GET | `/api/ai/admin/stats` | Admin | LLM calls, failures and latency; LLM vs canned answers; answers and votes submitted |
| ai-player | POST / DELETE | `/internal/ai/players`, `/internal/ai/players/{id}` | Service | Create a bot for a room (called by room-service); remove one |

### Example: one vote, end to end

```powershell
$t = (Invoke-RestMethod -Method Post http://localhost:8080/api/auth/guest -ContentType application/json -Body '{"nickname":"Sam"}').access_token
```

```powershell
Invoke-RestMethod -Method Post http://localhost:8080/api/rooms/QKZT/join -Headers @{ Authorization = "Bearer $t" }
```

```powershell
Invoke-RestMethod -Method Post http://localhost:8080/api/input/votes -Headers @{ Authorization = "Bearer $t" } -ContentType application/json -Body '{"room_code":"QKZT","matchup_id":"g_7f3k9q-r2-m3","answer_slot":"A"}'
```

The vote returns `202 {"status": "accepted"}`; the result arrives over the websocket.

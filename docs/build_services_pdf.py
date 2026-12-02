"""Builds docs/Punchline-Services.pdf: one section per service (what it does, what it
exposes, what it connects to, who uses it) and a section on the punchline_common library.

  .venv\\Scripts\\python docs/build_services_pdf.py
"""

import pathlib

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

OUT = pathlib.Path(__file__).resolve().parent / "Punchline-Services.pdf"

INK = colors.HexColor("#1b1037")
ACCENT = colors.HexColor("#c2334a")
MUTED = colors.HexColor("#5d5675")
RULE = colors.HexColor("#d9d3ee")
HEAD_BG = colors.HexColor("#efeaff")

base = getSampleStyleSheet()
S = {
    "title": ParagraphStyle("title", parent=base["Title"], fontName="Helvetica-Bold", fontSize=24,
                            textColor=INK, alignment=TA_LEFT, leading=29, spaceAfter=8),
    "subtitle": ParagraphStyle("subtitle", parent=base["Normal"], fontSize=11, textColor=MUTED, spaceAfter=14),
    "h1": ParagraphStyle("h1", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=17,
                         textColor=INK, spaceBefore=6, spaceAfter=6),
    "h2": ParagraphStyle("h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=13.5,
                         textColor=ACCENT, spaceBefore=12, spaceAfter=3),
    "h3": ParagraphStyle("h3", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=10.5,
                         textColor=INK, spaceBefore=7, spaceAfter=2),
    "body": ParagraphStyle("body", parent=base["Normal"], fontName="Helvetica", fontSize=9.5,
                           leading=13, textColor=INK, spaceAfter=4),
    "bullet": ParagraphStyle("bullet", parent=base["Normal"], fontName="Helvetica", fontSize=9.5,
                             leading=12.5, textColor=INK, leftIndent=12, bulletIndent=2, spaceAfter=1.5),
    "cell": ParagraphStyle("cell", parent=base["Normal"], fontName="Helvetica", fontSize=8.5,
                           leading=10.8, textColor=INK),
    "cellb": ParagraphStyle("cellb", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=8.5,
                            leading=10.8, textColor=INK),
    "meta": ParagraphStyle("meta", parent=base["Normal"], fontName="Helvetica", fontSize=8.5,
                           leading=11, textColor=MUTED, spaceAfter=2),
}


def code(text: str) -> str:
    return f'<font face="Courier" size="8.5">{text}</font>'


def P(text, style="body"):
    return Paragraph(text, S[style])


def bullets(items):
    return [Paragraph(t, S["bullet"], bulletText="•") for t in items]


def table(rows, widths, header=True):
    data = [[Paragraph(str(c), S["cellb" if header and i == 0 else "cell"]) for c in r]
            for i, r in enumerate(rows)]
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if header:
        style.append(("BACKGROUND", (0, 0), (-1, 0), HEAD_BG))
    t.setStyle(TableStyle(style))
    return t


W = 7.0 * inch   # usable width


# ----------------------------------------------------------------------------- content

SERVICES = [
    {
        "name": "auth-service",
        "port": "8001 (local) / 8000 in the container",
        "prefix": "/api/auth",
        "does": "Creates accounts and issues every token in the system: registered users (with refresh tokens), "
                "short-lived guest tokens for players who only give a nickname, AI-player tokens and 30-day service "
                "tokens. Tokens are RS256 JWTs; auth-service publishes the public key (JWKS) so every other service "
                "can check tokens locally without calling it. Guest and AI tokens are stateless, so only registered "
                "accounts touch the database.",
        "exposes": [
            ("POST", "/api/auth/register", "Public", "Create an account; returns tokens (409 if the name is taken)"),
            ("POST", "/api/auth/login", "Public", "Username and password; returns access and refresh tokens"),
            ("POST", "/api/auth/guest", "Public", "Nickname only; returns a 2-hour guest token"),
            ("POST", "/api/auth/refresh", "Public", "Refresh token in, new access token out"),
            ("GET", "/api/auth/me", "Player", "The caller's profile"),
            ("GET", "/api/auth/.well-known/jwks.json", "Public", "Public signing key for local token checks"),
            ("GET", "/api/auth/admin/users", "Admin", "List users (paged)"),
            ("PATCH", "/api/auth/admin/users/{id}/role", "Admin", "Promote or demote a user"),
            ("POST", "/internal/auth/ai-token", "Service", "Player token for an AI player"),
        ],
        "cli": "python -m app.cli create-admin &lt;user&gt; &lt;password&gt; and mint-service-token &lt;service&gt;.",
        "services": ["None. It is the root of trust and calls no other service."],
        "tech": [
            "MongoDB: database <b>auth</b>, collection <b>users</b> (bcrypt password hashes).",
            "Kafka: produces <b>metrics.requests</b> (usage stats for every request).",
            "RSA private key from <b>secrets/jwt_private.pem</b> (a Kubernetes Secret in the cloud).",
        ],
        "used_by": [
            "web-client: guest tokens for every player, audience member and host; sign-in, account "
            "creation and token refresh for players with accounts.",
            "admin-dashboard: admin login.",
            "Every other Python service: fetches the JWKS once and caches it to verify tokens.",
            "ai-player-service: <b>/internal/auth/ai-token</b>, one player token per AI player.",
        ],
    },
    {
        "name": "room-service",
        "port": "8002",
        "prefix": "/api/rooms",
        "does": "The single owner of game state. It creates rooms with 4-letter codes, seats up to 8 players and "
                "puts everyone else in the audience, and drives each game through its state machine: LOBBY, "
                "ANSWERING, VOTING, TALLYING, MATCHUP_RESULT, ROUND_END, GAME_OVER (and CLOSED). It assigns "
                "matchups, runs every timer, counts answers and votes to close phases early, asks scoring-service "
                "for a tally, keeps game standings, and closes idle lobbies after 30 minutes. Every transition is "
                "a <b>game.events</b> message. Timers are stored in MongoDB, so a restart resumes every game. When a game ends it saves the full "
                "record (standings plus every prompt, both answers, authors, votes and points) as the game history "
                "that signed-in players can browse.",
        "exposes": [
            ("POST", "/api/rooms", "Player", "Create a room; the caller becomes host"),
            ("GET", "/api/rooms/{code}", "Player", "Room snapshot"),
            ("POST", "/api/rooms/{code}/join", "Player", "Join as player (lobby, under 8) or audience"),
            ("POST", "/api/rooms/{code}/leave", "Player", "Leave the room"),
            ("PATCH", "/api/rooms/{code}/settings", "Host", "Rounds, timers, ai_fill, family friendly"),
            ("POST", "/api/rooms/{code}/start | /rematch | /skip", "Host", "Start, rematch, skip the current timer"),
            ("POST", "/api/rooms/{code}/kick/{player_id}", "Host", "Remove a player"),
            ("POST", "/api/rooms/{code}/ai-players", "Host", "Add one AI player in the lobby"),
            ("POST", "/api/rooms/{code}/close", "Host", "Close the room (before or after a game only)"),
            ("GET", "/api/rooms/{code}/my-prompts", "Player", "The caller's prompts this round"),
            ("GET", "/api/rooms/history/me", "Player", "The caller's finished games, newest first (summaries)"),
            ("GET", "/api/rooms/history/{game_id}", "Player", "One finished game with every prompt, answer, vote "
             "and score; only for people who played in it (or admins)"),
            ("GET", "/api/rooms/admin/active | /admin/games", "Admin", "Live rooms; finished games"),
            ("GET", "/internal/rooms/{code}/snapshot", "Service", "Full snapshot for realtime-service"),
        ],
        "services": [
            "prompt-service: <b>GET /internal/prompts/random</b> to draw prompts for each round (HTTP, service token).",
            "ai-player-service: <b>POST /internal/ai/players</b> to add an AI player (ai_fill on start, or the host's "
            "Add an AI player button); 10-second timeout, called inside the room lock.",
        ],
        "tech": [
            "Kafka produces: <b>game.events</b> (every transition) and <b>tally.requested</b> markers on "
            "<b>votes.cast</b>, plus <b>metrics.requests</b>.",
            "Kafka consumes (group <b>room-svc</b>): <b>answers.submitted</b>, <b>votes.cast</b>, <b>matchup.results</b>.",
            "MongoDB: database <b>room</b>, collections <b>rooms</b>, <b>games</b> (finished games with "
            "their full history), <b>timers</b>. Active rooms are also kept in memory (room-service is their "
            "only writer).",
        ],
        "used_by": [
            "web-client: creating, joining, starting and running rooms; the My previous games screens.",
            "realtime-service: the internal snapshot for every new websocket.",
            "input, scoring, leaderboard, realtime, stats and ai-player read its <b>game.events</b>.",
        ],
    },
    {
        "name": "prompt-service",
        "port": "8003",
        "prefix": "/api/prompts",
        "does": "Stores the prompt library (80 seed prompts in app/data/prompts.json), serves random prompts "
                "for each round while avoiding ones a room has already seen, lets admins add, edit and retire "
                "prompts, and keeps per-prompt statistics (times used, sweeps, closest vote) from match results.",
        "exposes": [
            ("GET", "/api/prompts/packs", "Player", "Prompt packs and how many prompts each has"),
            ("GET | POST", "/api/prompts", "Admin", "Search and page prompts; add a prompt"),
            ("GET | PUT | DELETE", "/api/prompts/{id}", "Admin", "Read, edit, deactivate (soft delete)"),
            ("GET", "/internal/prompts/random", "Service", "count, pack, family_friendly, exclude; prompts for a round"),
        ],
        "cli": "python -m app.seed loads the seed prompts (safe to rerun).",
        "services": ["None directly (it only answers requests)."],
        "tech": [
            "MongoDB: database <b>prompt</b>, collection <b>prompts</b> ($sample for random draws; packs are "
            "counted with an aggregation).",
            "Kafka consumes (group <b>prompt-svc</b>): <b>matchup.results</b> for prompt stats. Produces "
            "<b>metrics.requests</b>.",
        ],
        "used_by": ["room-service: prompts for every round.", "Admins: prompt management."],
    },
    {
        "name": "input-service",
        "port": "8004",
        "prefix": "/api/input",
        "does": "Takes every answer and vote. It checks that the caller is in the room, that the answer is for "
                "their own prompt, that a voter is not one of the two authors, that the deadline has not passed "
                "and that nobody answers or votes twice, then publishes the accepted input to Kafka. It has no "
                "database: everything it needs is held in memory, rebuilt by replaying Kafka on startup, so the "
                "busiest path never spends the free MongoDB tier's operations. It is the service the autoscaler "
                "(1 to 6 pods) and the load test focus on.",
        "exposes": [
            ("POST", "/api/input/answers", "Player", "202 accepted; 403 not yours; 409 already answered; 410 too late"),
            ("POST", "/api/input/votes", "Player", "202 accepted; 403 author or not in room; 409 already voted; 410 closed"),
            ("GET", "/api/input/answers/{room_code}/status", "Host", "Who has answered (no text)"),
            ("GET", "/api/input/votes/{matchup_id}/count", "Host", "Votes received so far"),
        ],
        "services": ["None over HTTP."],
        "tech": [
            "Kafka produces: <b>answers.submitted</b>, <b>votes.cast</b>, <b>metrics.requests</b>.",
            "Kafka consumes (broadcast, no group, from the earliest offset): <b>game.events</b>, "
            "<b>answers.submitted</b>, <b>votes.cast</b>. /ready waits until the replay is done.",
            "No database.",
        ],
        "used_by": [
            "web-client: players and audience submit answers and votes.",
            "ai-player-service: AI answers and votes, sent with each AI player's own token.",
            "room, scoring and realtime consume the events it publishes.",
        ],
    },
    {
        "name": "scoring-service",
        "port": "8005",
        "prefix": "/api/scoring",
        "does": "Turns votes into points. It buffers each open matchup's votes in memory (first vote per voter "
                "counts). When room-service's <b>tally.requested</b> marker arrives on the same partition, it "
                "computes the result (vote share of a 1,000-point pool, doubled in the last round, plus a sweep "
                "bonus, with forfeit and void cases), saves one document per matchup, and publishes the result "
                "and each author's updated game total. Offsets are committed only past fully tallied matchups, "
                "so a crash or rebalance loses no votes. It autoscales from 1 to 6 pods.",
        "exposes": [
            ("GET", "/api/scoring/matchups/{matchup_id}", "Player", "Final result of one matchup"),
            ("GET", "/api/scoring/games/{game_id}/matchups", "Player", "Every result of a game"),
        ],
        "services": ["None over HTTP."],
        "tech": [
            "Kafka consumes (group <b>scoring-svc</b>): <b>votes.cast</b> (votes and tally markers).",
            "Kafka produces: <b>matchup.results</b>, <b>scores.updated</b>, <b>metrics.requests</b>.",
            "MongoDB: database <b>scoring</b>, collection <b>matchups</b> (no vote is ever written).",
        ],
        "used_by": [
            "room-service (matchup.results) moves the game on and updates standings.",
            "realtime-service shows results; prompt-service updates prompt stats; leaderboard-service "
            "reads scores.updated.",
        ],
    },
    {
        "name": "leaderboard-service",
        "port": "8006",
        "prefix": "/api/leaderboard",
        "does": "Keeps a leaderboard per game and all-time totals per player (games played, wins, total points). "
                "Game totals are written with $set from the absolute total in each event and each finished game "
                "is recorded once, so redelivered Kafka messages never double-count. Ties share a rank.",
        "exposes": [
            ("GET", "/api/leaderboard/games/{game_id}", "Player", "Ranked board for one game"),
            ("GET", "/api/leaderboard/alltime", "Public",
             "All-time top players. Options: limit (default 20), include_ai, registered_only=true for players "
             "with accounts only"),
            ("GET", "/api/leaderboard/players/{id}", "Player", "One player's totals and rank"),
        ],
        "services": ["None over HTTP."],
        "tech": [
            "Kafka consumes (group <b>leaderboard-svc</b>): <b>scores.updated</b>, <b>game.events</b> (game.over).",
            "MongoDB: database <b>leaderboard</b>, collections <b>game_scores</b>, <b>player_totals</b>, "
            "<b>games_done</b>.",
            "Kafka produces <b>metrics.requests</b>.",
        ],
        "used_by": [
            "web-client: the Leaderboard button (all-time totals of players with accounts, with games played "
            "and wins). During a game the web client gets live standings from the websocket instead.",
            "Tests and other clients read game boards and player totals over REST.",
        ],
    },
    {
        "name": "realtime-service",
        "port": "8007",
        "prefix": "/ws and /api/realtime",
        "does": "The websocket hub and the only service clients keep a connection to. On connect it verifies the "
                "token, fetches the room snapshot from room-service, checks the caller is the host, a player or "
                "audience, and sends a personal snapshot. The client says which screen it is (view=host for the "
                "projector, view=player for a phone), so one signed-in account can host and play at the same "
                "time. It then turns Kafka events into messages: each player receives only their own prompts, and only eligible voters get vote buttons. Every pod reads every "
                "event, so any pod can serve any player without sticky sessions. It runs 2 fixed replicas.",
        "exposes": [
            ("WS", "/ws/rooms/{code}?token=&lt;jwt&gt;&amp;view=host|player", "Player", "Live game stream (join over REST first); "
             "close codes 4401, 4403, 4404, 4410"),
            ("GET", "/api/realtime/admin/connections", "Admin", "Open sockets per room on this pod"),
        ],
        "services": ["room-service: <b>GET /internal/rooms/{code}/snapshot</b> (HTTP, service token)."],
        "tech": [
            "Kafka consumes (broadcast, from the latest offset): <b>game.events</b>, <b>answers.submitted</b>, "
            "<b>votes.cast</b>, <b>matchup.results</b>.",
            "Kafka produces <b>metrics.requests</b>, including websocket connects and closes.",
            "No database: connections and per-room state are in memory.",
        ],
        "used_by": ["web-client: host screen, player phones and audience phones."],
    },
    {
        "name": "ai-player-service",
        "port": "8008",
        "prefix": "/api/ai",
        "does": "Runs the AI players. When room-service asks for one, it picks a persona (Dad Jokes, Chaos Gremlin, "
                "Deadpan, Drama Queen, Wholesome, Tech Bro) and a nickname not used in the room, gets the bot a "
                "player token from auth-service and stores the bot. It then follows <b>game.events</b>: when "
                "prompts are handed out, an LLM (Groq, openai/gpt-oss-20b) writes each bot's answer in its "
                "persona's style; when voting opens, each eligible bot votes A or B <b>at random</b>, so text other "
                "players typed never reaches the model (no prompt-injection path) and AI votes add no bias of "
                "their own. Bots pause 3 to 12 s before answering and 1.5 to 6 s before voting, always finishing "
                "before the deadline, and submit through input-service's public API with their own token, so "
                "they pass the same checks as a human. With no API key, or when the LLM is slow, rate-limited or "
                "returns nothing, a bot uses a canned answer for its persona, so a game never waits on the LLM.",
        "exposes": [
            ("GET", "/api/ai/personas", "Player", "The personas (id, name, description)"),
            ("GET", "/api/ai/admin/stats", "Admin", "LLM calls, failures, empty replies, rate limits and latency; "
             "LLM vs canned answers; answers and votes submitted; active bots"),
            ("POST", "/internal/ai/players", "Service", "{room_code, persona?}: create and register a bot; returns "
             "{player_id, nickname, persona}. No LLM call, so it stays fast"),
            ("DELETE", "/internal/ai/players/{id}", "Service", "Forget a bot"),
        ],
        "cli": "python -m app.llm \"&lt;prompt&gt;\" (from services/ai-player-service) checks the API key: one answer per persona.",
        "services": [
            "auth-service: <b>POST /internal/auth/ai-token</b> (service token).",
            "input-service: <b>POST /api/input/answers</b> and <b>/api/input/votes</b> with each bot's player "
            "token; 403/404 are retried briefly because input-service may not have read the round yet.",
            "Groq API: one chat completion per AI answer (reasoning_effort low, at most 4 calls at a time, "
            "8 s timeout, one retry for an empty reply or a short rate limit).",
        ],
        "tech": [
            "Kafka consumes (group <b>ai-player-svc</b>, from the latest offset): <b>game.events</b> "
            "(prompts.assigned, voting.opened, settings, player.left, room.closed). Events past their deadline "
            "are skipped. Produces <b>metrics.requests</b>.",
            "MongoDB: database <b>ai</b>, collection <b>bots</b>, so a restarted pod still knows its bots.",
        ],
        "used_by": [
            "room-service: ai_fill (top up to 3 or 8 players on start) and the host's Add an AI player button.",
            "Admins: /api/ai/admin/stats.",
        ],
    },
    {
        "name": "stats-service",
        "port": "8009",
        "prefix": "/api/stats",
        "does": "Provides the required administrative usage statistics. It aggregates every request event into "
                "one-minute buckets per service and route (count, 4xx, 5xx, latency histogram) and computes "
                "p50/p95/p99 for any window from the merged histograms. It also tracks game analytics, active "
                "rooms, open sockets, service health (by polling each /health) and Kafka throughput and "
                "consumer lag. Every endpoint is admin only.",
        "exposes": [
            ("GET", "/api/stats/endpoints?window=1h", "Admin", "Per service and route: count, req/s, 4xx, 5xx, p50/p95/p99"),
            ("GET", "/api/stats/endpoints/{service}", "Admin", "Same, one service"),
            ("GET", "/api/stats/timeseries", "Admin", "Requests and latency per minute"),
            ("GET", "/api/stats/services", "Admin", "Up or down, and active pods"),
            ("GET", "/api/stats/live", "Admin", "Active rooms, sockets, req/s, 4xx and 5xx rates, events/s"),
            ("GET", "/api/stats/games?window=7d", "Admin", "Games, players, length, AI share"),
            ("GET", "/api/stats/kafka", "Admin", "Messages per minute by topic, lag by consumer group"),
        ],
        "services": ["Every Python service: <b>GET /health</b> every 15 seconds."],
        "tech": [
            "Kafka consumes (group <b>stats-svc</b>): <b>metrics.requests</b>, <b>game.events</b>.",
            "Kafka admin API: committed offsets and end offsets for lag.",
            "MongoDB: database <b>stats</b>, collections <b>endpoint_minute</b> (7-day TTL) and <b>game_daily</b>.",
        ],
        "used_by": ["admin-dashboard: every number on the Overview and Endpoints pages."],
    },
    {
        "name": "admin-dashboard",
        "port": "8050",
        "prefix": "/admin",
        "does": "The single monitoring tool: a Plotly Dash app (served by gunicorn) behind an admin login. "
                "The Overview page shows rooms, sockets, request rate, 4xx (client) and 5xx (server) rates, "
                "service health and a request-rate chart; the Endpoints page shows the per-endpoint statistics "
                "table with a latency chart for the selected route. It refreshes every 5 seconds and sends an "
                "expired session back to the login page. Pods and Kafka pages are not built yet.",
        "exposes": [
            ("GET | POST", "/admin/login", "Public", "Sign-in form (admin accounts only)"),
            ("GET", "/admin/, /admin/endpoints", "Admin session", "Overview and Endpoints pages"),
            ("GET", "/admin/logout", "Admin session", "Sign out"),
        ],
        "services": [
            "auth-service: <b>POST /api/auth/login</b>.",
            "stats-service: <b>/api/stats/*</b> with the admin's token.",
        ],
        "tech": ["Flask signed, HttpOnly session cookie; no database and no Kafka."],
        "used_by": ["Admins in a browser."],
    },
    {
        "name": "web-client",
        "port": "served through the gateway (local http://localhost:8080)",
        "prefix": "/",
        "does": "The React + Vite single-page app, built into static files and served by nginx. It has a home "
                "screen (join or host), a host screen for the projector (room code, lobby settings including AI "
                "fill, answer and vote progress, results, leaderboard, start, skip, rematch, close) and phone "
                "screens for players (answer prompts, vote) and the audience (vote only). Anyone can open the "
                "all-time Leaderboard. Players can also sign in or create an account (remembered across tabs); "
                "while signed in they play under the account and can browse My previous games, with every "
                "prompt and answer of each game. Without an account, each browser tab keeps its own guest session.",
        "exposes": [("GET", "/ and its assets", "Public", "The game UI")],
        "services": [
            "auth-service: guest tokens, sign-in, account creation, token refresh.",
            "room-service: rooms and game control; game history (<b>/api/rooms/history/*</b>).",
            "input-service: answers and votes.",
            "realtime-service: the websocket.",
            "leaderboard-service: <b>/api/leaderboard/alltime?registered_only=true</b>.",
        ],
        "tech": ["nginx (static files only; routing is done by the gateway)."],
        "used_by": ["Players, audience members and hosts."],
    },
]

INFRA = [
    ("Gateway", "Local: an nginx container on port 8080 (deploy/local/gateway.conf). Cloud: the Kubernetes "
                "Gateway API (Cilium) behind one DigitalOcean load balancer. Both route /api/&lt;service&gt;, "
                "/ws, /admin and / identically; /internal/* is never routed, so internal endpoints are "
                "unreachable from outside."),
    ("Kafka", "One Apache Kafka 3.9 broker in KRaft mode. Seven topics: game.events, answers.submitted, "
              "votes.cast (12 partitions), matchup.results, scores.updated, metrics.requests and dlq. "
              "Game topics are keyed by room code, so a room's events stay in order on one partition."),
    ("MongoDB", "One database per service on one cluster: a local mongo:8 container, or MongoDB Atlas "
                "(free M0 tier) in the cloud. No service reads another service's database."),
    ("LLM API", "Groq's free tier (OpenAI-compatible chat completions, model openai/gpt-oss-20b) writes the "
                "AI players' answers. The key is LLM_API_KEY (.env locally, the punchline-secrets Secret in the "
                "cloud). Free-tier limits: 8,000 tokens per minute and 1,000 requests per day on this model."),
    ("Load test", "Locust on the presenter's laptop (loadtest/): one simulated room = a host and 8 players with "
                  "their own tokens and websockets, run in steps from 40 to 320 players against the public IP. "
                  "run-steps.ps1 saves CSV and HTML results per step; analyze.py charts p95 latency per run."),
]

TOPICS = [
    {
        "name": "game.events",
        "meta": [("Key", "room code"), ("Partitions", "6"), ("Retention", "24 hours"),
                 ("Produced by", "room-service"),
                 ("Consumed by", "input-service (broadcast, from the earliest offset), realtime-service (broadcast, "
                                 "from the latest offset), leaderboard-service (group leaderboard-svc), stats-service "
                                 "(group stats-svc), ai-player-service (group ai-player-svc)")],
        "about": "The game's timeline: one message for every state change of every room. Each carries the room's "
                 "<b>room_seq</b>, which increases by one per message, so clients can ignore stale updates.",
        "events": [
            ("room.created", "host_id, settings (rounds, answer/vote/reveal/round-end seconds, ai_fill, family_friendly, pack)"),
            ("room.settings_changed", "settings"),
            ("player.joined", "id, nickname, is_ai, role (player or audience); persona for AI players"),
            ("player.left", "player_id, role, kicked"),
            ("game.started", "game_id, players [id, nickname, is_ai], audience count, settings"),
            ("round.started", "round, rounds, multiplier (2 in the last round), answer_deadline"),
            ("prompts.assigned", "round, answer_deadline, matchups [matchup_id, prompt_id, prompt_text, player_a, player_b]"),
            ("answering.closed", "round, missing [matchup_id, player_id]"),
            ("voting.opened", "matchup_id, prompt_text, answers {A, B} (authors hidden), eligible_voters, vote_deadline, index, count"),
            ("voting.closed", "matchup_id"),
            ("matchup.revealed", "matchup_id, reveal_deadline, standings (ranked; ties share a place)"),
            ("round.ended", "round, standings"),
            ("game.over", "game_id, room_code, started_at, ended_at, length_s, players, audience, standings, winner_id, winner_ids, rounds"),
            ("room.closed", "reason (expired or closed_by_host)"),
        ],
    },
    {
        "name": "answers.submitted",
        "meta": [("Key", "room code"), ("Partitions", "6"), ("Retention", "24 hours"),
                 ("Produced by", "input-service"),
                 ("Consumed by", "room-service (group room-svc), input-service (broadcast), realtime-service (broadcast)")],
        "about": "Every accepted answer. room-service stores the text in the room and closes answering early once "
                 "all are in; input-service pods use it to block double answers; realtime shows progress.",
        "events": [("answer.submitted", "matchup_id, player_id, text (up to 80 characters), submitted_at")],
    },
    {
        "name": "votes.cast",
        "meta": [("Key", "room code"), ("Partitions", "12 (the scaling experiment: up to 12 scoring pods)"),
                 ("Retention", "24 hours"),
                 ("Produced by", "input-service (votes), room-service (tally markers)"),
                 ("Consumed by", "scoring-service (group scoring-svc), room-service (group room-svc), "
                                 "input-service (broadcast), realtime-service (broadcast)")],
        "about": "Every accepted vote, followed by room-service's tally marker for that matchup. Because both use the "
                 "room code as key, the marker lands on the same partition behind every vote, so the scoring pod "
                 "that owns the partition already holds all the votes when it tallies.",
        "events": [
            ("vote.cast", "matchup_id, voter_id, answer_slot (A or B)"),
            ("tally.requested", "matchup_id, game_id, round, multiplier, prompt_id, authors {A, B}, nicknames {A, B}, "
                                "status (scored, forfeit or void), answered_slot (for a forfeit)"),
        ],
    },
    {
        "name": "matchup.results",
        "meta": [("Key", "room code"), ("Partitions", "6"), ("Retention", "7 days"),
                 ("Produced by", "scoring-service"),
                 ("Consumed by", "room-service (group room-svc), prompt-service (group prompt-svc), "
                                 "realtime-service (broadcast)")],
        "about": "The scored outcome of every matchup. room-service moves the game on and updates standings, "
                 "prompt-service updates prompt statistics, and realtime shows the reveal.",
        "events": [("matchup.result", "matchup_id, game_id, prompt_id, round, status, votes {A, B}, authors {A, B}, "
                                      "points {A, B}, sweep, winner_id")],
    },
    {
        "name": "scores.updated",
        "meta": [("Key", "room code"), ("Partitions", "6"), ("Retention", "7 days"),
                 ("Produced by", "scoring-service"), ("Consumed by", "leaderboard-service (group leaderboard-svc)")],
        "about": "One message per author per matchup with that player's new game total. The total is absolute, "
                 "so leaderboard-service can write it with $set and a redelivered message changes nothing.",
        "events": [("score.updated", "game_id, player_id, nickname, delta, total (for this game)")],
    },
    {
        "name": "metrics.requests",
        "meta": [("Key", "service name"), ("Partitions", "6"), ("Retention", "3 days"),
                 ("Produced by", "every Python service (MetricsMiddleware); realtime-service also for websockets"),
                 ("Consumed by", "stats-service (group stats-svc)")],
        "about": "The raw material of the usage-statistics requirement: one message per HTTP request (health "
                 "checks excluded) and per websocket connect or close.",
        "events": [("request.completed", "service, pod, kind (http or ws), method (WS and WS_CLOSE for websockets), "
                                         "route template, status (or close code), latency_ms, role")],
    },
    {
        "name": "dlq",
        "meta": [("Key", "the original message's key"), ("Partitions", "3"), ("Retention", "7 days"),
                 ("Produced by", "any consumer, after a message fails 3 times or cannot be parsed"),
                 ("Consumed by", "nobody: inspected by hand")],
        "about": "The dead-letter queue. A bad message is parked here so it cannot block its partition.",
        "events": [("(no envelope)", "consumer (which consumer gave up), error, message (the original message)")],
    },
]

DATABASES = [
    {
        "name": "auth", "owner": "auth-service",
        "collections": [
            ("users", "Registered accounts only (guest and AI tokens are never stored). "
                      "Fields: _id (u_...), username (lowercase), password_hash (bcrypt), role (player or admin), "
                      "is_guest, created_at.", "unique username"),
        ],
    },
    {
        "name": "room", "owner": "room-service",
        "collections": [
            ("rooms", "One document per room, rewritten on every change (active rooms are also kept in memory). "
                      "Fields: _id (r_...), room_code, active, host_id, host_nickname, phase, room_seq, settings, "
                      "players [id, nickname, is_ai, left], audience [id, nickname], game (game_id, round, multiplier, "
                      "matchup_index, matchups with prompt, authors, answers {A, B}, status, eligible voters and "
                      "result; seen_prompts; standings), past_game_ids, deadline, timer_id, created_at, updated_at.",
             "unique room_code where active is true (codes are reused after a room closes); phase"),
            ("games", "One record per finished game: game_id, room_code, started_at, ended_at, length_s, players, "
                      "audience count, standings, winner_id, winner_ids, rounds, and matchups (every matchup's "
                      "round, prompt_text, answers {A, B}, authors, nicknames, votes, points, status and sweep). "
                      "Served as the players' game history.",
             "unique game_id; ended_at; {players.id, ended_at} for each player's history"),
            ("timers", "Every phase deadline so a restarted room-service can resume games: _id (t_...), room_code, "
                       "kind (answering_end, voting_end, tally, result_timeout, reveal_end, round_end_end, "
                       "room_expire), due_at, fired_at (null until it fires or is cancelled).", "{fired_at, due_at}"),
        ],
    },
    {
        "name": "prompt", "owner": "prompt-service",
        "collections": [
            ("prompts", "The prompt library: _id (p_ plus a hash of the text, so re-seeding never duplicates), text, "
                        "pack, tags, family_friendly, source (seed or admin), active, times_used, sweeps, "
                        "closest_margin, recent_matchups (last 50, so a redelivered result is not counted twice), "
                        "created_at. Packs are counted with an aggregation; there is no packs collection.",
             "{pack, active, family_friendly}; text index on text"),
        ],
    },
    {
        "name": "scoring", "owner": "scoring-service",
        "collections": [
            ("matchups", "One result per matchup, written once: _id and matchup_id, game_id, room_code, round, "
                         "prompt_id, status, authors {A, B}, nicknames {A, B}, votes {A, B} (counts only, never "
                         "individual votes), points {A, B}, sweep, winner_id, created_at. Used to rebuild game "
                         "totals after a restart.", "game_id"),
        ],
    },
    {
        "name": "leaderboard", "owner": "leaderboard-service",
        "collections": [
            ("game_scores", "Live board per game: game_id, player_id, nickname, room_code, total.",
             "unique {game_id, player_id}; {game_id, total descending}"),
            ("player_totals", "All-time totals per player: _id (player_id), nickname, is_ai, games_played, wins, "
                              "total_points.", "total_points descending"),
            ("games_done", "Just the game_id of every game already added to the all-time totals, so a redelivered "
                           "game.over is counted once.", "_id (game_id)"),
        ],
    },
    {
        "name": "ai", "owner": "ai-player-service",
        "collections": [
            ("bots", "One document per AI player: _id (the player id), room_code, nickname, persona, token (its "
                     "player JWT) and expires_at. Written once per bot and reloaded on startup.",
             "room_code; TTL on expires_at (removed when the token expires)"),
        ],
    },
    {
        "name": "stats", "owner": "stats-service",
        "collections": [
            ("endpoint_minute", "One document per minute per service, method, route and kind (flushed in one bulk "
                                "write each minute): minute, minute_at, service, method, route, kind (http or ws), "
                                "count, e4 (4xx), e5 (5xx), sum_ms, max_ms, hist (request counts in latency buckets: "
                                "5, 10, 25, 50, 100, 250, 500 ms, 1, 2.5, 5 s and above).",
             "{service, route, minute}; TTL deletes documents after 7 days"),
            ("game_daily", "Per-day game analytics: _id and day, games, players, ai_players, audience, total_length_s.",
             "_id (day)"),
        ],
    },
]

COMMON = [
    ("__init__.py", "Marks the package and holds its version number."),
    ("config.py", "<b>BaseServiceSettings</b>: the settings every service shares, read from environment "
                  "variables (service name, log level, Kafka address and on/off switch, MongoDB URI, database "
                  "and pool size, JWKS URL, JWT issuer, service token). Each service subclasses it for its own "
                  "settings."),
    ("app.py", "<b>build_service_app()</b>: the standard FastAPI setup. It configures JSON logging, starts the "
               "Kafka producer and any consumers, connects MongoDB, installs the token verifier, the metrics "
               "middleware and the error handlers, adds /health and /ready (Kafka, MongoDB and any extra "
               "checks), and serves the API docs under the service's own prefix. Every Python service is "
               "built with it."),
    ("auth.py", "Token checking. <b>JWKSVerifier</b> fetches and caches auth-service's public keys; "
                "<b>StaticKeyVerifier</b> uses a known key (auth-service itself, tests). "
                "<b>get_current_user</b> reads the Bearer token and returns a <b>CurrentUser</b> (id, nickname, "
                "role, guest and AI flags) or a 401; <b>require_role</b>, <b>require_player</b>, "
                "<b>require_admin</b> and <b>require_service</b> return 403 for the wrong role. It also records "
                "the caller's role for the usage statistics."),
    ("errors.py", "<b>ApiError</b> and the exception handlers that give every error the same JSON shape "
                  "<b>{\"error\": {\"code\", \"message\", \"request_id\"}}</b>, including validation errors (422), "
                  "MongoDB duplicate keys (409) and unexpected errors (500)."),
    ("events.py", "The Kafka contract: topic names (<b>Topics</b>), the <b>EventEnvelope</b> every message "
                  "uses (event id, type, room code, game id, room sequence number, timestamps, producer, trace "
                  "id, payload) and typed payloads such as <b>RequestCompleted</b>, <b>VoteCast</b>, "
                  "<b>TallyRequested</b> and <b>MatchupResult</b>."),
    ("kafka.py", "<b>EventProducer</b>: idempotent, acks=all, JSON, with a fire-and-forget mode for metrics "
                 "and an in-memory mode for tests. <b>EventConsumer</b>: group mode (pods share partitions, "
                 "offsets committed after handling, or at custom safe points for scoring) or broadcast mode "
                 "(every pod reads everything); 3 retries then the dlq topic; tracks the current message "
                 "position and whether the backlog has been read."),
    ("metrics.py", "The core of the usage-statistics requirement. <b>MetricsMiddleware</b> times every HTTP "
                   "request and publishes a request.completed event with the route template (for example "
                   "/api/rooms/{code}/join), status, latency, role and pod; it also adds an X-Request-ID "
                   "header. <b>record_ws_event()</b> does the same for websocket connects and closes."),
    ("mongo.py", "One PyMongo async client per process with a capped connection pool (the free Atlas tier "
                 "allows 500 connections), plus helpers to get the service's database and close the client."),
    ("http.py", "<b>ServiceClient</b>: calls another service's /internal routes with this service's token, "
                "with a timeout, and turns connection failures and error responses into a 502."),
    ("logging.py", "JSON log lines on stdout (time, level, service, message, and trace id, room code or event "
                   "type when present), so one vote can be followed across services with kubectl logs."),
    ("testing.py", "<b>TestKeys</b>: an in-process RSA key that mints tokens for any role and builds the "
                   "matching verifier, so every service's tests run without auth-service."),
]


# ----------------------------------------------------------------------------- layout

def service_section(svc):
    parts = [P(svc["name"], "h2"),
             P(f"Port: {svc['port']} &nbsp;&nbsp;|&nbsp;&nbsp; Path prefix: {code(svc['prefix'])}", "meta"),
             P("What it does", "h3"), P(svc["does"])]
    rows = [["Method", "Path", "Auth", "Purpose"]] + [[m, code(p), a, d] for m, p, a, d in svc["exposes"]]
    parts += [P("What it exposes", "h3"), table(rows, [0.8 * inch, 2.9 * inch, 0.7 * inch, 2.6 * inch])]
    if svc.get("cli"):
        parts.append(Spacer(1, 3))
        parts.append(P(f"Command line: {svc['cli']}", "meta"))
    parts += [P("Connects to: services", "h3")] + bullets(svc["services"])
    parts += [P("Connects to: technology", "h3")] + bullets(svc["tech"])
    parts += [P("Used by", "h3")] + bullets(svc["used_by"])
    return parts


def build():
    doc = SimpleDocTemplate(str(OUT), pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch,
                            topMargin=0.7 * inch, bottomMargin=0.7 * inch,
                            title="Punchline services reference", author="Punchline project")

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(0.75 * inch, 0.45 * inch, "Punchline: services reference")
        canvas.drawRightString(letter[0] - 0.75 * inch, 0.45 * inch, f"Page {d.page}")
        canvas.restoreState()

    story = [
        P("Punchline: services reference", "title"),
        P("What each microservice does, what it exposes, what it connects to and who uses it, "
          "plus the shared punchline_common library.", "subtitle"),
        P("At a glance", "h1"),
        P("Clients reach everything through one gateway. Services that take player input publish to Kafka; "
          "the services that react to those events subscribe to them. Only realtime-service holds websocket "
          "connections, and only room-service owns game state. Auth levels used below: <b>Public</b> (no token), "
          "<b>Player</b> (any valid token), <b>Host</b> (the player who created the room), <b>Admin</b> "
          "(role admin) and <b>Service</b> (role service, /internal routes that the gateway never exposes)."),
    ]
    overview = [["Service", "Role", "Data", "Kafka (produces / consumes)"]]
    overview += [
        ["auth", "Accounts and tokens", "auth", "metrics / none"],
        ["room", "Game state machine", "room", "game.events, tally markers / answers, votes, results"],
        ["prompt", "Prompt library", "prompt", "metrics / matchup.results"],
        ["input", "Answers and votes", "none", "answers, votes / game.events, answers, votes (broadcast)"],
        ["scoring", "Tallies votes into points", "scoring", "results, scores / votes.cast"],
        ["leaderboard", "Game and all-time rankings", "leaderboard", "metrics / scores, game.over"],
        ["realtime", "Websocket hub", "none", "websocket metrics / game, answers, votes, results (broadcast)"],
        ["ai-player", "AI players (LLM answers)", "ai", "metrics / game.events"],
        ["stats", "Usage statistics API", "stats", "none / metrics.requests, game.events"],
        ["admin-dashboard", "Monitoring UI", "none", "none"],
        ["web-client", "Game UI, accounts, history, leaderboard", "none", "none"],
    ]
    story.append(table(overview, [1.15 * inch, 1.75 * inch, 0.85 * inch, 3.25 * inch]))
    story.append(Spacer(1, 6))
    story.append(P("Every Python service also publishes one metrics.requests event per HTTP request.", "meta"))

    story.append(P("Infrastructure", "h3"))
    story.append(table([["Piece", "What it is"]] + [[n, d] for n, d in INFRA], [1.3 * inch, 5.7 * inch]))

    story.append(PageBreak())
    story.append(P("Services", "h1"))
    for svc in SERVICES:
        parts = service_section(svc)
        story.append(KeepTogether(parts[:5]))   # heading, meta, description and table start together
        story.extend(parts[5:])
        story.append(Spacer(1, 6))

    story.append(PageBreak())
    story.append(P("Kafka topics", "h1"))
    story.append(P("One broker holds seven topics. Every message (except in dlq) is an <b>EventEnvelope</b>: "
                   "event_id, event_type, schema_version, room_code, game_id, room_seq (game.events only), "
                   "occurred_at, producer, trace_id and a <b>payload</b>. The tables below list each topic's event "
                   "types and payload fields. <b>Group</b> consumers share partitions between pods; <b>broadcast</b> "
                   "consumers (no group) have every pod read everything."))
    for t in TOPICS:
        block = [P(t["name"], "h2"),
                 table([[k, v] for k, v in t["meta"]], [1.1 * inch, 5.9 * inch], header=False),
                 Spacer(1, 4), P(t["about"])]
        rows = [["Event type", "Payload fields"]] + [[code(e), f] for e, f in t["events"]]
        story.append(KeepTogether(block + [table(rows, [1.6 * inch, 5.4 * inch])]))
        story.append(Spacer(1, 4))

    story.append(PageBreak())
    story.append(P("MongoDB databases", "h1"))
    story.append(P("Each service that stores data has its own database on one cluster (a local mongo:8 container, "
                   "or MongoDB Atlas free tier M0 in the cloud), and no service reads another's database. "
                   "input-service, realtime-service, admin-dashboard and web-client have no database. The design "
                   "keeps MongoDB off the vote path: writes happen per answer, per matchup and per game, not per vote."))
    for db in DATABASES:
        rows = [["Collection", "What it contains", "Indexes"]] + [[code(c), d, i] for c, d, i in db["collections"]]
        title = f"{db['name']} <font size=10 color='#5d5675'>(owned by {db['owner']})</font>"
        story.append(KeepTogether([P(title, "h2"), table(rows, [1.3 * inch, 3.9 * inch, 1.8 * inch])]))
        story.append(Spacer(1, 4))

    story.append(PageBreak())
    story.append(P("The punchline_common library", "h1"))
    story.append(P("A pip-installable package in libs/punchline-common that every Python service installs "
                   "first in its Docker image. It keeps the cross-cutting pieces in one place: token checks, "
                   "the per-endpoint usage statistics, Kafka handling, the event formats, MongoDB access, "
                   "errors and logging. Because every service uses the same middleware and error handlers, "
                   "the usage-statistics and access-control requirements are met once, for all services."))
    story.append(table([["File", "What it does and is responsible for"]] + [[code(f), d] for f, d in COMMON],
                       [1.2 * inch, 5.8 * inch]))
    story.append(Spacer(1, 8))
    story.append(P("Typical service startup: a service defines its routers and settings, then calls "
                   "build_service_app(), which wires in config, logging, the producer and consumers, MongoDB, "
                   "the verifier, the metrics middleware, the error handlers and the health checks.", "meta"))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    build()

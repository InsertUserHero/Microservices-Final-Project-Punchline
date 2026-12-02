"""Punchline admin dashboard (Plotly Dash), served under /admin.

Pages: Overview (live KPIs, service health, request rate) and Endpoints (the required
per-endpoint usage statistics, with a latency chart for the selected route).
Login posts to auth-service; only admin tokens are accepted. The token lives in
Flask's signed, HttpOnly session cookie and is sent as the Bearer token on every
stats call.

Run: gunicorn app:server --workers 1 --threads 4 -b 0.0.0.0:8050
"""

import html as html_escape
import os
import secrets
import time

import dash
import dash_bootstrap_components as dbc
import flask
import httpx
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, dash_table, dcc, html, no_update

AUTH_URL = os.environ.get("AUTH_URL", "http://auth-service:8000").rstrip("/")
STATS_URL = os.environ.get("STATS_URL", "http://stats-service:8000").rstrip("/")
BASE = "/admin/"

server = flask.Flask(__name__)
server.secret_key = os.environ.get("SESSION_SECRET") or secrets.token_hex(32)
server.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

# ---------------------------------------------------------------- auth (plain Flask)

LOGIN_PAGE = """<!doctype html><html><head><title>Punchline Admin - Sign in</title>
<style>body{{font-family:system-ui,sans-serif;background:#222;color:#eee;display:flex;justify-content:center;padding-top:12vh}}
form{{background:#303030;padding:2rem;border-radius:8px;width:300px}}input{{width:100%;padding:.5rem;margin:.4rem 0 1rem;box-sizing:border-box}}
button{{width:100%;padding:.6rem;background:#375a7f;color:#fff;border:0;border-radius:4px}}.err{{color:#e74c3c}}</style></head>
<body><form method="post"><h2>Punchline Admin</h2><p class="err">{error}</p>
<label>Username<input name="username" autofocus></label><label>Password<input name="password" type="password"></label>
<button type="submit">Sign in</button></form></body></html>"""


@server.route("/admin/login", methods=["GET", "POST"])
def login():
    if flask.request.method == "GET":
        return LOGIN_PAGE.format(error="")
    form = flask.request.form
    try:
        r = httpx.post(f"{AUTH_URL}/api/auth/login", timeout=5,
                       json={"username": form.get("username", ""), "password": form.get("password", "")})
        if r.status_code != 200:
            return LOGIN_PAGE.format(error="Wrong username or password."), 401
        token = r.json()["access_token"]
        expires_in = int(r.json().get("expires_in", 3600))
        if r.json()["user"]["role"] != "admin":
            return LOGIN_PAGE.format(error="That account is not an admin."), 403
    except (httpx.HTTPError, KeyError):
        return LOGIN_PAGE.format(error="auth-service is not reachable."), 502
    flask.session["token"] = token
    flask.session["expires_at"] = time.time() + expires_in - 30   # a little before the token itself
    flask.session["user"] = html_escape.escape(form.get("username", ""))
    return flask.redirect(BASE)


@server.route("/admin/logout")
def logout():
    flask.session.clear()
    return flask.redirect("/admin/login")


def session_valid() -> bool:
    return "token" in flask.session and flask.session.get("expires_at", 0) > time.time()


@server.before_request
def guard():
    path = flask.request.path
    if not path.startswith("/admin") or path == "/admin/login" or session_valid():
        return None
    if "_dash-update-component" in path:
        # Let the redirect callback through so an open page can send itself to the login page.
        output = (flask.request.get_json(silent=True) or {}).get("output", "")
        if output.startswith("redirect."):
            return None
        return flask.jsonify({"error": "signed out"}), 401
    flask.session.clear()
    return flask.redirect("/admin/login")


# ---------------------------------------------------------------- stats client

def stats(path: str, **params):
    """GET a stats-service endpoint with the admin's token. Returns (data, error)."""
    try:
        r = httpx.get(f"{STATS_URL}{path}", params=params, timeout=2.0,
                      headers={"Authorization": f"Bearer {flask.session.get('token', '')}"})
        if r.status_code == 401:
            flask.session.clear()          # the redirect callback sends the page to the login screen
            return None, "Session expired: sign in again."
        r.raise_for_status()
        return r.json(), None
    except httpx.HTTPError as exc:
        return None, f"stats-service unavailable ({exc.__class__.__name__})"


# ---------------------------------------------------------------- layout

app = Dash(__name__, server=server, url_base_pathname=BASE, title="Punchline Admin",
           external_stylesheets=[dbc.themes.DARKLY], suppress_callback_exceptions=True)

WINDOWS = [{"label": w, "value": w} for w in ("5m", "15m", "1h", "6h", "24h", "7d")]


def pct(live: dict, key: str) -> str:
    return f"{live[key] * 100:.1f}%" if key in live else "-"


def kpi(title: str, value_id: str) -> dbc.Col:
    return dbc.Col(dbc.Card(dbc.CardBody([html.Div(title, className="text-muted small"),
                                          html.H3("-", id=value_id, className="mb-0")])), md=True)


def overview_page():
    return html.Div([
        dbc.Row([kpi("Rooms active (30 min)", "kpi-rooms"), kpi("Connected sockets", "kpi-sockets"),
                 kpi("Requests / s (5 min)", "kpi-rps"), kpi("4xx rate (client)", "kpi-4xx"),
                 kpi("5xx rate (server)", "kpi-5xx"),
                 kpi("Game events / s", "kpi-events")], className="g-3 mb-4"),
        dbc.Row([
            dbc.Col([html.H5("Services"), html.Div(id="services-table")], md=5),
            dbc.Col([html.H5("Requests per second, last hour"), dcc.Graph(id="rps-chart", config={"displayModeBar": False})], md=7),
        ]),
    ])


def endpoints_page():
    return html.Div([
        dbc.Row([
            dbc.Col(html.H5("Per-endpoint usage statistics"), md=8),
            dbc.Col(dcc.Dropdown(id="window", options=WINDOWS, value="1h", clearable=False,
                                 style={"color": "#222"}), md=4),
        ], className="mb-2"),
        dash_table.DataTable(
            id="endpoint-table",
            columns=[{"name": n, "id": i} for n, i in [
                ("Service", "service"), ("Method", "method"), ("Route", "route"), ("Count", "count"),
                ("Req/s", "req_per_s"), ("4xx", "errors_4xx"), ("5xx", "errors_5xx"),
                ("p50 ms", "p50_ms"), ("p95 ms", "p95_ms"), ("p99 ms", "p99_ms"), ("Max ms", "max_ms")]],
            sort_action="native", filter_action="native", row_selectable="single", page_size=15,
            style_table={"overflowX": "auto"},
            style_header={"backgroundColor": "#303030", "fontWeight": "600"},
            style_cell={"backgroundColor": "#222", "color": "#eee", "border": "1px solid #444",
                        "fontFamily": "system-ui", "fontSize": 13},
        ),
        html.H6("Latency over time for the selected row", className="mt-4"),
        dcc.Graph(id="endpoint-chart", config={"displayModeBar": False}),
    ])


app.layout = html.Div([
    dcc.Location(id="url"),
    dcc.Location(id="redirect", refresh=True),   # set to the login page when the session ends
    dcc.Interval(id="refresh", interval=5000),
    dbc.NavbarSimple(brand="Punchline Admin", color="primary", dark=True, className="mb-3", children=[
        dbc.NavItem(dbc.NavLink("Overview", href=BASE, active="exact")),
        dbc.NavItem(dbc.NavLink("Endpoints", href=BASE + "endpoints", active="exact")),
        dbc.NavItem(dbc.NavLink("Sign out", href="/admin/logout", external_link=True)),
    ]),
    dbc.Container([dbc.Alert(id="error", color="danger", is_open=False), html.Div(id="page")], fluid=True),
])


def dark_figure(fig: go.Figure) -> go.Figure:
    fig.update_layout(template="plotly_dark", height=320, margin=dict(l=40, r=20, t=20, b=40),
                      legend=dict(orientation="h", y=-0.25), paper_bgcolor="rgba(0,0,0,0)")
    return fig


@app.callback(Output("redirect", "href"), Input("refresh", "n_intervals"))
def redirect_when_signed_out(_):
    """Runs every 5 s: an expired or rejected session goes straight back to the login page."""
    if session_valid():
        return no_update
    flask.session.clear()
    return "/admin/login"


@app.callback(Output("page", "children"), Input("url", "pathname"))
def route(pathname):
    return endpoints_page() if pathname and pathname.rstrip("/").endswith("endpoints") else overview_page()


@app.callback(
    Output("kpi-rooms", "children"), Output("kpi-sockets", "children"), Output("kpi-rps", "children"),
    Output("kpi-4xx", "children"), Output("kpi-5xx", "children"), Output("kpi-events", "children"), Output("services-table", "children"),
    Output("rps-chart", "figure"), Output("error", "children"), Output("error", "is_open"),
    Input("refresh", "n_intervals"), Input("url", "pathname"),
)
def refresh_overview(_, __):
    live, err1 = stats("/api/stats/live")
    services, err2 = stats("/api/stats/services")
    series, err3 = stats("/api/stats/timeseries", window="1h")
    error = err1 or err2 or err3
    live = live or {}
    rows = (services or {}).get("services", [])
    table = dbc.Table([html.Thead(html.Tr([html.Th("Service"), html.Th("Status"), html.Th("Pods active (2 min)")]))] + [
        html.Tbody([html.Tr([
            html.Td(s["service"]),
            html.Td(dbc.Badge("up" if s["up"] else "down" if s["up"] is False else "no probe",
                              color="success" if s["up"] else "danger" if s["up"] is False else "secondary")),
            html.Td(s["pod_count"]),
        ]) for s in rows])
    ], size="sm", bordered=False, hover=True) if rows else html.P("No data yet.", className="text-muted")
    points = (series or {}).get("points", [])
    fig = dark_figure(go.Figure(go.Scatter(x=[p["minute"] for p in points], y=[p["req_per_s"] for p in points],
                                           mode="lines", name="req/s", line=dict(width=2))))
    fig.update_yaxes(title="requests / s", rangemode="tozero")
    return (live.get("active_rooms", "-"), live.get("connected_sockets", "-"), live.get("requests_per_s", "-"),
            pct(live, "client_error_rate"), pct(live, "server_error_rate"), live.get("game_events_per_s", "-"),
            table, fig, error or "", bool(error))


@app.callback(Output("endpoint-table", "data"), Input("refresh", "n_intervals"), Input("window", "value"))
def refresh_endpoints(_, window):
    data, _err = stats("/api/stats/endpoints", window=window or "1h")
    return (data or {}).get("rows", [])


@app.callback(Output("endpoint-chart", "figure"), Input("endpoint-table", "selected_rows"),
              Input("refresh", "n_intervals"), State("endpoint-table", "data"), State("window", "value"))
def endpoint_chart(selected, _, rows, window):
    fig = go.Figure()
    if selected and rows and selected[0] < len(rows):
        row = rows[selected[0]]
        series, _err = stats("/api/stats/timeseries", service=row["service"], route=row["route"], window=window or "1h")
        points = (series or {}).get("points", [])
        x = [p["minute"] for p in points]
        fig.add_trace(go.Scatter(x=x, y=[p["p50_ms"] for p in points], name="p50 ms", mode="lines+markers"))
        fig.add_trace(go.Scatter(x=x, y=[p["p95_ms"] for p in points], name="p95 ms", mode="lines+markers"))
        fig.add_trace(go.Bar(x=x, y=[p["count"] for p in points], name="requests", yaxis="y2", opacity=0.3))
        fig.update_layout(yaxis=dict(title="latency (ms)", rangemode="tozero"),
                          yaxis2=dict(title="requests / min", overlaying="y", side="right", rangemode="tozero"),
                          title=dict(text=f"{row['service']} {row['method']} {row['route']}", font=dict(size=13)))
    else:
        fig.add_annotation(text="Select a row above", showarrow=False, font=dict(size=14))
        fig.update_xaxes(visible=False)
        fig.update_yaxes(visible=False)
    return dark_figure(fig)


if __name__ == "__main__":
    app.run(debug=True, port=8050)

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.tokens import TokenIssuer, load_private_key


class FakeUsers:
    """In-memory stand-in for UserRepository."""

    def __init__(self):
        self.docs: dict[str, dict] = {}

    async def by_username(self, username):
        return next((d for d in self.docs.values() if d["username"] == username), None)

    async def by_id(self, user_id):
        return self.docs.get(user_id)

    async def create(self, username, password_hash, role="player"):
        doc = {"_id": f"u_{len(self.docs) + 1}", "username": username,
               "password_hash": password_hash, "role": role}
        self.docs[doc["_id"]] = doc
        return doc

    async def page(self, page, size):
        docs = list(self.docs.values())
        return docs[(page - 1) * size: page * size], len(docs)

    async def set_role(self, user_id, role):
        if user_id not in self.docs:
            return None
        self.docs[user_id]["role"] = role
        return self.docs[user_id]


@pytest.fixture(scope="module")
def pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


@pytest.fixture
def settings(pem):
    return Settings(jwt_private_key=pem, kafka_enabled=False)


@pytest.fixture
def client(settings):
    users = FakeUsers()
    with TestClient(create_app(settings, users=users)) as c:
        c.users = users
        yield c


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_register_login_me_refresh(client):
    r = client.post("/api/auth/register", json={"username": "Sam_1", "password": "hunter2hunter2"})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["username"] == "sam_1"

    dup = client.post("/api/auth/register", json={"username": "sam_1", "password": "hunter2hunter2"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "USERNAME_TAKEN"

    bad = client.post("/api/auth/login", json={"username": "sam_1", "password": "wrongpassword"})
    assert bad.status_code == 401

    tokens = client.post("/api/auth/login", json={"username": "sam_1", "password": "hunter2hunter2"}).json()
    me = client.get("/api/auth/me", headers=bearer(tokens["access_token"]))
    assert me.json()["nickname"] == "sam_1"

    # A refresh token cannot be used as an access token, but can mint one.
    assert client.get("/api/auth/me", headers=bearer(tokens["refresh_token"])).status_code == 401
    fresh = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert fresh.status_code == 200 and "access_token" in fresh.json()


def test_guest_token(client):
    r = client.post("/api/auth/guest", json={"nickname": "  Pat  "})
    body = r.json()
    me = client.get("/api/auth/me", headers=bearer(body["access_token"])).json()
    assert me["nickname"] == "Pat" and me["is_guest"] and me["role"] == "player"
    assert client.post("/api/auth/guest", json={"nickname": "   "}).status_code == 422


def test_jwks_verifies_issued_tokens(client):
    import jwt

    jwks = client.get("/api/auth/.well-known/jwks.json").json()
    token = client.post("/api/auth/guest", json={"nickname": "Pat"}).json()["access_token"]
    key = jwt.PyJWK(jwks["keys"][0]).key
    claims = jwt.decode(token, key, algorithms=["RS256"], issuer="punchline-auth")
    assert claims["role"] == "player"
    assert jwt.get_unverified_header(token)["kid"] == jwks["keys"][0]["kid"]


def test_admin_endpoints_need_admin(client, settings):
    issuer = TokenIssuer(load_private_key(settings), settings)
    player = client.post("/api/auth/register", json={"username": "pat", "password": "password123"}).json()
    assert client.get("/api/auth/admin/users", headers=bearer(player["access_token"])).status_code == 403

    admin = issuer.user_tokens({"_id": "u_admin", "username": "root", "role": "admin"})["access_token"]
    users = client.get("/api/auth/admin/users", headers=bearer(admin)).json()
    assert users["total"] == 1
    uid = users["items"][0]["id"]
    promoted = client.patch(f"/api/auth/admin/users/{uid}/role", json={"role": "admin"}, headers=bearer(admin))
    assert promoted.json()["role"] == "admin"


def test_ai_token_is_internal_and_service_only(client, settings):
    issuer = TokenIssuer(load_private_key(settings), settings)
    guest = client.post("/api/auth/guest", json={"nickname": "Pat"}).json()["access_token"]
    body = {"nickname": "Robo", "persona": "dad-jokes"}
    assert client.post("/internal/auth/ai-token", json=body, headers=bearer(guest)).status_code == 403

    service = issuer.service("ai-player-service")
    r = client.post("/internal/auth/ai-token", json=body, headers=bearer(service))
    assert r.status_code == 200
    me = client.get("/api/auth/me", headers=bearer(r.json()["access_token"])).json()
    assert me["is_ai"] and me["role"] == "player"

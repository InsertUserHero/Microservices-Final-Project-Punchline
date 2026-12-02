from punchline_common.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "auth-service"
    mongodb_db: str = "auth"

    # The RS256 private key, either inline (PEM text) or as a file path.
    jwt_private_key: str = ""
    jwt_private_key_file: str = ""

    access_ttl_seconds: int = 2 * 3600
    refresh_ttl_seconds: int = 7 * 24 * 3600
    guest_ttl_seconds: int = 2 * 3600
    ai_ttl_seconds: int = 6 * 3600
    service_ttl_seconds: int = 30 * 24 * 3600

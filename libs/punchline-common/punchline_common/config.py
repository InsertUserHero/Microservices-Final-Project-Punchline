from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseServiceSettings(BaseSettings):
    """Settings every service shares. Each service subclasses this for its own extras.

    Values come from environment variables (case-insensitive), e.g. KAFKA_BOOTSTRAP.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "unknown-service"
    log_level: str = "INFO"

    # Kafka. KAFKA_ENABLED=false swaps in an in-memory producer (unit tests).
    kafka_bootstrap: str = "localhost:9092"
    kafka_enabled: bool = True

    # MongoDB. The pool is capped because the free Atlas tier allows 500 connections in total.
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = ""
    mongodb_max_pool_size: int = 10

    # JWT verification
    jwks_url: str = ""
    jwt_issuer: str = "punchline-auth"

    # Token this service sends on /internal/... calls to other services
    service_token: str = ""

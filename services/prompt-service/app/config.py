from punchline_common.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "prompt-service"
    mongodb_db: str = "prompt"

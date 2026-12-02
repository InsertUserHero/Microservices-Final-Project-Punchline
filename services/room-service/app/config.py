from typing import Literal

from pydantic import BaseModel, Field

from punchline_common.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "room-service"
    mongodb_db: str = "room"
    prompt_url: str = "http://prompt-service:8000"
    ai_url: str = ""                 # empty until ai-player-service exists
    tally_grace_seconds: float = 1.0
    result_timeout_seconds: float = 15.0
    room_expire_minutes: int = 30    # after GAME_OVER
    lobby_idle_minutes: float = 30   # a lobby with no joins, leaves or setting changes


class RoomSettings(BaseModel):
    rounds: int = Field(3, ge=1, le=5)
    answer_seconds: int = Field(60, ge=5, le=180)
    vote_seconds: int = Field(20, ge=3, le=60)
    reveal_seconds: int = Field(6, ge=1, le=20)
    round_end_seconds: int = Field(10, ge=1, le=30)
    ai_fill: Literal["off", "minimum", "full"] = "off"
    family_friendly: bool = False
    pack: str | None = None


class SettingsPatch(BaseModel):
    rounds: int | None = Field(None, ge=1, le=5)
    answer_seconds: int | None = Field(None, ge=5, le=180)
    vote_seconds: int | None = Field(None, ge=3, le=60)
    reveal_seconds: int | None = Field(None, ge=1, le=20)
    round_end_seconds: int | None = Field(None, ge=1, le=30)
    ai_fill: Literal["off", "minimum", "full"] | None = None
    family_friendly: bool | None = None
    pack: str | None = None


MIN_PLAYERS = 3
MAX_PLAYERS = 8
MAX_AUDIENCE = 200

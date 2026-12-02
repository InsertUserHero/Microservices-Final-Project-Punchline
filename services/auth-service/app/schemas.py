from typing import Literal

from pydantic import BaseModel, Field, field_validator

Nickname = Field(min_length=1, max_length=16)


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=8)

    @field_validator("username")
    @classmethod
    def lower(cls, v: str) -> str:
        return v.lower()

    @field_validator("password")
    @classmethod
    def bcrypt_limit(cls, v: str) -> str:
        if len(v.encode()) > 72:
            raise ValueError("password must be at most 72 bytes")
        return v


class GuestRequest(BaseModel):
    nickname: str = Nickname

    @field_validator("nickname")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("nickname cannot be blank")
        return v


class RefreshRequest(BaseModel):
    refresh_token: str


class AiTokenRequest(BaseModel):
    nickname: str = Nickname
    persona: str = Field(default="default", max_length=40)


class RoleChange(BaseModel):
    role: Literal["player", "admin"]


class UserOut(BaseModel):
    id: str
    username: str | None = None
    nickname: str
    role: str
    is_guest: bool = False
    is_ai: bool = False

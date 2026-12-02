import hashlib

from pydantic import BaseModel, Field, field_validator


def prompt_id(text: str) -> str:
    """Stable id from the text, so re-seeding never creates duplicates."""
    normalized = " ".join(text.lower().split())
    return "p_" + hashlib.sha1(normalized.encode()).hexdigest()[:10]


class PromptIn(BaseModel):
    text: str = Field(min_length=5, max_length=200)
    pack: str = Field(default="classic", min_length=1, max_length=40, pattern=r"^[a-z0-9-]+$")
    tags: list[str] = Field(default_factory=list, max_length=10)
    family_friendly: bool = True

    @field_validator("text")
    @classmethod
    def clean(cls, v: str) -> str:
        return " ".join(v.split())


class PromptUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=5, max_length=200)
    pack: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")
    tags: list[str] | None = None
    family_friendly: bool | None = None
    active: bool | None = None


class PromptOut(BaseModel):
    id: str
    text: str
    pack: str
    tags: list[str]
    family_friendly: bool
    active: bool
    source: str
    times_used: int = 0
    sweeps: int = 0
    closest_margin: float | None = None

    @classmethod
    def from_doc(cls, doc: dict) -> "PromptOut":
        return cls(id=doc["_id"], **{k: v for k, v in doc.items() if k in cls.model_fields and k != "id"})


class RandomPrompt(BaseModel):
    id: str
    text: str

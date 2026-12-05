from typing import Literal

from pydantic import BaseModel, Field


class SourceState(BaseModel):
    active: bool
    reason: str = Field(default="", max_length=2000)


class NASRegistration(BaseModel):
    path: str = Field(min_length=1, max_length=2000)
    source_id: str | None = None


class ScanEntry(BaseModel):
    path: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ScanConfirmation(BaseModel):
    entries: list[ScanEntry] = Field(min_length=1, max_length=100)
    ignore: bool = False


class URLRegistration(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    source_id: str | None = None


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    mode: Literal["keyword", "hybrid", "vector"] = "hybrid"
    historical: bool = False
    source_ids: list[str] = Field(default_factory=list)
    limit: int = Field(default=8, ge=1, le=30)


class AskRequest(SearchRequest):
    model_id: str | None = None


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    protocol: Literal["openai", "anthropic"] = "openai"
    base_url: str
    api_key: str = Field(min_length=1)
    allow_fallback: bool = False


class ConnectionUpdate(BaseModel):
    enabled: bool | None = None
    api_key: str | None = None
    allow_fallback: bool | None = None


class ModelCreate(BaseModel):
    connection_id: str
    name: str = Field(min_length=1, max_length=150)
    capabilities: list[Literal["chat", "embedding", "rerank"]] = Field(min_length=1)
    parameters: dict[str, int | float] = Field(default_factory=dict)


class RouteUpdate(BaseModel):
    model_id: str
    fallback_ids: list[str] = Field(default_factory=list)
    expected_revision: int | None = Field(default=None, ge=0)


class WikiCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)


class WikiUpdate(BaseModel):
    content: str = Field(max_length=100000)
    revision: int
    publish: bool = False


class ReviewDecision(BaseModel):
    status: Literal["accepted", "rejected"]
    decision: str = Field(min_length=1, max_length=2000)


class FeedbackCreate(BaseModel):
    answer_id: str
    kind: Literal["helpful", "incorrect", "missing", "outdated"]
    comment: str = Field(default="", max_length=2000)

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class SourceState(BaseModel):
    active: bool
    reason: str = Field(default="", max_length=2000)


class NASRegistration(BaseModel):
    path: str = Field(min_length=1, max_length=2000)
    source_id: str | None = None
    category_id: str | None = None


class ScanEntry(BaseModel):
    path: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    category_id: str | None = None


class ScanConfirmation(BaseModel):
    entries: list[ScanEntry] = Field(min_length=1, max_length=100)
    ignore: bool = False
    category_id: str | None = None


class URLRegistration(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    source_id: str | None = None
    category_id: str | None = None


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    mode: Literal["keyword", "hybrid", "vector"] = "hybrid"
    historical: bool = False
    source_ids: list[str] = Field(default_factory=list)
    limit: int = Field(default=8, ge=1, le=30)
    category_id: str | None = None


class AskRequest(SearchRequest):
    model_id: str | None = None
    conversation_id: UUID | None = None
    follow_up_to: UUID | None = None


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    protocol: Literal["openai", "anthropic"] = "openai"
    base_url: str
    api_key: str = Field(min_length=1)
    allow_fallback: bool = False


class ConnectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    protocol: Literal["openai", "anthropic"] | None = None
    base_url: str | None = None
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
    content: str = Field(default="", max_length=100000)
    generate: bool = True
    source_ids: list[str] = Field(default_factory=list, max_length=20)
    category_id: str | None = "unclassified"
    tags: list[str] = Field(default_factory=list, max_length=20)


class WikiUpdate(BaseModel):
    content: str = Field(max_length=100000)
    revision: int
    publish: bool = False
    title: str | None = Field(default=None, min_length=1, max_length=255)
    tags: list[str] | None = Field(default=None, max_length=20)


class WikiFileImportDecision(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=1)
    status: Literal["accepted", "rejected"]


class ReviewDecision(BaseModel):
    status: Literal["accepted", "rejected"]
    decision: str = Field(min_length=1, max_length=2000)


class RelationDecision(BaseModel):
    card_id: str
    source_id: str
    card_version_id: str
    source_version_id: str
    status: Literal["accepted", "rejected"]
    decision: str = Field(min_length=1, max_length=2000)


class FeedbackCreate(BaseModel):
    answer_id: str
    kind: Literal["helpful", "incorrect", "missing", "outdated"]
    comment: str = Field(default="", max_length=2000)


class SimpleSetup(BaseModel):
    chat_model_id: str | None = None
    embedding_model_id: str | None = None
    automatic: bool = True
    expected_revision: int | None = Field(default=None, ge=0)


class PresetSetup(BaseModel):
    provider: Literal["deepseek", "bailian", "siliconflow"]
    api_key: str = Field(min_length=1, max_length=4096)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = None
    chat_model: str | None = Field(default=None, max_length=150)
    embedding_model: str | None = Field(default=None, max_length=150)
    verify: bool = True
    automatic: bool = True
    quick: bool = False
    expected_revision: int | None = Field(default=None, ge=0)


class ProcessingRequest(BaseModel):
    source_ids: list[str] = Field(default_factory=list, max_length=100)
    category_id: str | None = None

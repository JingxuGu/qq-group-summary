from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from app.summarizer.preferences import SearchTerm


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotificationCandidate(StrictModel):
    title: str = Field(min_length=1)
    original_text: str = Field(min_length=1)
    source_message_id: str = Field(min_length=1)
    dedup_key: str = Field(min_length=1)
    update_text: str | None = None


class BriefSummary(StrictModel):
    overview: str = Field(min_length=1, max_length=320)
    notifications: list[NotificationCandidate] = Field(default_factory=list)
    lookup_terms: list[SearchTerm] = Field(default_factory=list,max_length=2)


class TechnicalNote(StrictModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    term: str = Field(min_length=1, max_length=100)
    explanation: str = Field(min_length=1, max_length=400)


class OpenQuestion(StrictModel):
    question: str = Field(min_length=1)
    source_message_id: str = Field(min_length=1)
    quote: str = Field(min_length=1, description="原消息中表达这项疑问或待确认事项的连续原句")


class FocusedSummary(BriefSummary):
    technical_notes: list[TechnicalNote] = Field(default_factory=list, max_length=3)
    unresolved_questions: list[OpenQuestion] = Field(default_factory=list)
    resources: list[str] = Field(default_factory=list)


class DetailedSummary(FocusedSummary):
    overview: str = Field(min_length=1)
    qa_summary: str = ""
    disagreements: list[str] = Field(default_factory=list)
    consensus: list[str] = Field(default_factory=list)
    knowledge_tags: list[str] = Field(default_factory=list)
    noteworthy: list[str] = Field(default_factory=list)
    plans: list[str] = Field(default_factory=list)

from pydantic import BaseModel


class AskRequest(BaseModel):
    question: str


class SourceItem(BaseModel):
    doc_id: str
    doc_title: str
    page: int
    snippet: str
    score: float


class AskResponse(BaseModel):
    answer: SourceItem | None
    sources: list[SourceItem]
    message: str | None = None

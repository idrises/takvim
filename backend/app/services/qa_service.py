import re
from sqlalchemy.orm import Session
from ..models.chunk import Chunk
from ..models.document import Document
from ..schemas.qa import AskResponse, SourceItem


def _tokenize(text: str) -> list[str]:
    tokens = re.split(r"[^a-zA-Z0-9ğüşöçıİĞÜŞÖÇ]+", text.lower())
    return [t for t in tokens if len(t) > 2]


def answer_question(db: Session, question: str, limit: int = 3) -> AskResponse:
    tokens = _tokenize(question)
    if not tokens:
        return AskResponse(answer=None, sources=[], message="Dökümanda bulunamadı.")

    chunks = db.query(Chunk).all()
    scored: list[tuple[Chunk, float]] = []
    for chunk in chunks:
        text = chunk.text.lower()
        score = sum(text.count(t) for t in tokens)
        if score > 0:
            scored.append((chunk, float(score)))

    if not scored:
        return AskResponse(answer=None, sources=[], message="Dökümanda bulunamadı.")

    scored.sort(key=lambda x: x[1], reverse=True)
    top = scored[:limit]

    sources: list[SourceItem] = []
    for chunk, score in top:
        doc = db.query(Document).filter(Document.id == chunk.doc_id).first()
        if not doc:
            continue
        sources.append(
            SourceItem(
                doc_id=doc.id,
                doc_title=doc.title,
                page=chunk.page,
                snippet=chunk.text,
                score=score,
            )
        )

    if not sources:
        return AskResponse(answer=None, sources=[], message="Dökümanda bulunamadı.")

    return AskResponse(answer=sources[0], sources=sources)

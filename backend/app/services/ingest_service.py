import os
import shutil
import uuid
from typing import Iterable
import fitz
from sqlalchemy.orm import Session
from ..core.config import settings
from ..db.session import SessionLocal
from ..models.document import Document
from ..models.chunk import Chunk


def _ensure_dirs() -> None:
    os.makedirs(settings.incoming_root, exist_ok=True)
    os.makedirs(settings.docs_root, exist_ok=True)


def _chunk_text(text: str, max_chars: int = 800) -> Iterable[str]:
    text = text.replace("\n", " ").strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        chunks.append(text[start:end].strip())
        start = end
    return chunks


def ingest_file(db: Session, file_path: str) -> str:
    doc_id = str(uuid.uuid4())
    filename = os.path.basename(file_path)
    dest_path = os.path.join(settings.docs_root, f"{doc_id}.pdf")
    shutil.move(file_path, dest_path)

    doc = Document(id=doc_id, title=filename, path=dest_path)
    db.add(doc)
    db.commit()

    pdf = fitz.open(dest_path)
    for page_index in range(len(pdf)):
        page = pdf[page_index]
        text = page.get_text("text")
        for chunk_text in _chunk_text(text):
            chunk = Chunk(doc_id=doc_id, page=page_index + 1, text=chunk_text)
            db.add(chunk)
    db.commit()
    pdf.close()

    return doc_id


def ingest_once() -> int:
    _ensure_dirs()
    db = SessionLocal()
    try:
        files = [
            os.path.join(settings.incoming_root, f)
            for f in os.listdir(settings.incoming_root)
            if f.lower().endswith(".pdf")
        ]
        for file_path in files:
            ingest_file(db, file_path)
        return len(files)
    finally:
        db.close()


if __name__ == "__main__":
    count = ingest_once()
    print(f"Ingested {count} PDF(s).")

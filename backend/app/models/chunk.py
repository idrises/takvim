import uuid
from sqlalchemy import Column, String, Integer, Float, ForeignKey
from ..db.base import Base


class Chunk(Base):
    __tablename__ = "chunks"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    doc_id = Column(String, ForeignKey("documents.id"), nullable=False)
    page = Column(Integer, nullable=False)
    text = Column(String, nullable=False)
    score = Column(Float, default=0.0)

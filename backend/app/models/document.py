import uuid
from sqlalchemy import Column, String
from ..db.base import Base


class Document(Base):
    __tablename__ = "documents"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=False)
    path = Column(String, nullable=False)

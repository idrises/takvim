import os
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from ...core.config import settings
from ...core.deps import get_current_user, get_db
from ...models.document import Document

router = APIRouter(prefix="/docs", tags=["docs"])


@router.get("/{doc_id}/stream")
def stream_doc(doc_id: str, _user=Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    file_path = doc.path
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Document not found")
    filename = os.path.basename(file_path)
    return FileResponse(file_path, media_type="application/pdf", filename=filename)

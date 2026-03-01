from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from ...core.deps import get_current_user, get_db
from ...schemas.qa import AskRequest, AskResponse
from ...services.qa_service import answer_question

router = APIRouter(prefix="/qa", tags=["qa"])


@router.post("/ask", response_model=AskResponse)
def ask(payload: AskRequest, _user=Depends(get_current_user), db: Session = Depends(get_db)):
    return answer_question(db, payload.question)

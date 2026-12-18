from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import require
from app.db.session import get_db
from app.models import User
from app.schemas.ask import AskIn, AskOut
from app.services import ask as ask_service

router = APIRouter(prefix="/api/ask", tags=["ask"])


@router.post("", response_model=AskOut)
def ask_question(payload: AskIn, actor: User = Depends(require("ask")),
                 db: Session = Depends(get_db)):
    return ask_service.ask(db, actor, payload)

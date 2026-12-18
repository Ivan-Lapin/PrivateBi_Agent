import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from urllib.parse import quote

from app.api.deps import get_current_user, require
from app.core.errors import AppError
from app.db.session import get_db
from app.models import Chat, ChatMessage, User
from app.schemas.chats import (ChatCreateIn, ChatDetailOut, ChatPatchIn, ChatSummaryOut,
                               MessageOut, MessageQuestionIn, MessageSqlIn)
from app.services import chat_service
from app.services.audit import log_event

router = APIRouter(prefix="/api/chats", tags=["chats"])


def _chat_or_404(db: Session, chat_id: uuid.UUID, actor: User) -> Chat:
    chat = db.get(Chat, chat_id)
    if chat is None or chat.user_id != actor.id:
        raise AppError("NOT_FOUND", "Чат не найден", 404)
    return chat


def _message_or_404(db: Session, chat: Chat, message_id: uuid.UUID) -> ChatMessage:
    msg = db.get(ChatMessage, message_id)
    if msg is None or msg.chat_id != chat.id:
        raise AppError("NOT_FOUND", "Сообщение не найдено", 404)
    return msg


def _detail(db: Session, chat: Chat) -> ChatDetailOut:
    msgs = db.scalars(select(ChatMessage).where(ChatMessage.chat_id == chat.id)
                      .order_by(ChatMessage.seq)).all()
    base = chat_service.summary_out(db, chat)
    return ChatDetailOut(**base.model_dump(), messages=[chat_service.message_out(m) for m in msgs])


@router.post("", response_model=ChatDetailOut, status_code=201)
def create_chat(payload: ChatCreateIn, actor: User = Depends(require("ask")),
                db: Session = Depends(get_db)):
    chat = chat_service.create_chat(db, actor, payload.target_type, payload.target_id, payload.title)
    return _detail(db, chat)


@router.get("", response_model=list[ChatSummaryOut])
def list_chats(actor: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chats = db.scalars(select(Chat).where(Chat.user_id == actor.id)
                       .order_by(Chat.last_activity_at.desc(), Chat.created_at.desc())).all()
    return [chat_service.summary_out(db, c) for c in chats]


@router.get("/{chat_id}", response_model=ChatDetailOut)
def get_chat(chat_id: uuid.UUID, actor: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    return _detail(db, _chat_or_404(db, chat_id, actor))


@router.patch("/{chat_id}", response_model=ChatSummaryOut)
def rename_chat(chat_id: uuid.UUID, payload: ChatPatchIn,
                actor: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chat = _chat_or_404(db, chat_id, actor)
    title = payload.title.strip()[:200]
    if not title:
        raise AppError("VALIDATION_ERROR", "Название чата не может быть пустым", 422)
    chat.title = title
    log_event(db, "chat.renamed", actor_user_id=actor.id, chat_id=chat.id)
    db.commit()
    db.refresh(chat)
    return chat_service.summary_out(db, chat)


@router.delete("/{chat_id}")
def delete_chat(chat_id: uuid.UUID, actor: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    chat = _chat_or_404(db, chat_id, actor)
    log_event(db, "chat.deleted", actor_user_id=actor.id, chat_id=chat.id,
              payload={"title": chat.title})
    db.delete(chat)
    db.commit()
    return {"status": "deleted"}


@router.post("/{chat_id}/messages", response_model=MessageOut)
def ask_in_chat(chat_id: uuid.UUID, payload: MessageQuestionIn,
                actor: User = Depends(require("ask")), db: Session = Depends(get_db)):
    chat = _chat_or_404(db, chat_id, actor)
    msg = chat_service.add_message(db, actor, chat, payload.question)
    return chat_service.message_out(msg)


@router.post("/{chat_id}/messages/{message_id}/rerun", response_model=MessageOut)
def rerun_message(chat_id: uuid.UUID, message_id: uuid.UUID,
                  actor: User = Depends(require("ask")), db: Session = Depends(get_db)):
    chat = _chat_or_404(db, chat_id, actor)
    prev = _message_or_404(db, chat, message_id)
    msg = chat_service.add_message(db, actor, chat, prev.question)
    return chat_service.message_out(msg)


@router.post("/{chat_id}/messages/{message_id}/sql", response_model=MessageOut)
def edit_message_sql(chat_id: uuid.UUID, message_id: uuid.UUID, payload: MessageSqlIn,
                     actor: User = Depends(require("edit_sql")), db: Session = Depends(get_db)):
    chat = _chat_or_404(db, chat_id, actor)
    msg = _message_or_404(db, chat, message_id)
    updated = chat_service.edit_sql(db, actor, chat, msg, payload.sql)
    return chat_service.message_out(updated)


@router.get("/{chat_id}/messages/{message_id}/export")
def export_message(
    chat_id: uuid.UUID,
    message_id: uuid.UUID,
    fmt: str = Query(default="sql", alias="format", pattern="^(sql|csv|xlsx|html)$"),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chat = _chat_or_404(db, chat_id, actor)
    msg = _message_or_404(db, chat, message_id)
    builders = {"sql": chat_service.export_sql, "csv": chat_service.export_csv,
                "xlsx": chat_service.export_xlsx, "html": chat_service.export_html}
    content, media_type, filename = builders[fmt](msg)
    log_event(db, "export", actor_user_id=actor.id, chat_id=chat.id,
              payload={"format": fmt, "seq": msg.seq, "rows": msg.row_count})
    db.commit()
    headers = {
        "Content-Disposition": f"attachment; filename=\"answer_{msg.seq}.{fmt}\"; filename*=UTF-8''{quote(filename)}"
    }
    return Response(content=content, media_type=media_type, headers=headers)

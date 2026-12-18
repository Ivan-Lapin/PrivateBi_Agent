import datetime as dt

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import require
from app.core.errors import AppError
from app.core.security import encrypt_secret
from app.db.session import get_db
from app.models import User
from app.schemas.llm import LlmConfigIn, LlmConfigOut, LlmTestIn, LlmTestOut
from app.services import llm
from app.services.audit import log_event
from app.services.settings import set_setting

router = APIRouter(prefix="/api/settings/llm", tags=["llm"])


def _out(cfg: dict) -> LlmConfigOut:
    last = cfg.get("last_test") or {}
    return LlmConfigOut(
        provider=cfg.get("provider") or "ollama",
        base_url=cfg.get("base_url") or "",
        model=cfg.get("model") or "",
        temperature=float(cfg.get("temperature", 0.1)),
        timeout_s=int(cfg.get("timeout_s") or 60),
        max_tokens=int(cfg.get("max_tokens") or 1024),
        is_active=bool(cfg.get("is_active", True)),
        has_api_key=bool(cfg.get("api_key_enc")),
        configured=bool(cfg.get("base_url") and cfg.get("model")),
        last_test_at=last.get("at"),
        last_test_ok=last.get("ok"),
        last_test_code=last.get("code"),
        last_test_message=last.get("message"),
        last_test_ms=last.get("ms"),
    )


@router.get("", response_model=LlmConfigOut)
def get_llm_settings(_: User = Depends(require("manage_llm")), db: Session = Depends(get_db)):
    return _out(llm.get_config(db))


@router.put("", response_model=LlmConfigOut)
def put_llm_settings(payload: LlmConfigIn, actor: User = Depends(require("manage_llm")),
                     db: Session = Depends(get_db)):
    cfg = llm.get_config(db)
    new = {
        "provider": payload.provider,
        "base_url": payload.base_url,
        "model": payload.model,
        "temperature": payload.temperature,
        "timeout_s": payload.timeout_s,
        "max_tokens": payload.max_tokens,
        "is_active": payload.is_active,
    }
    if payload.clear_api_key:
        new["api_key_enc"] = None
    elif payload.api_key:
        new["api_key_enc"] = encrypt_secret(payload.api_key)
    else:
        new["api_key_enc"] = cfg.get("api_key_enc")

    same_endpoint = all(cfg.get(k) == new[k] for k in ("provider", "base_url", "model"))
    new["last_test"] = cfg.get("last_test") if same_endpoint else None

    set_setting(db, llm.LLM_SETTING_KEY, new, actor.id)
    log_event(db, "llm.configured", actor_user_id=actor.id,
              payload={"provider": new["provider"], "base_url": new["base_url"], "model": new["model"]})
    db.commit()
    return _out(new)


@router.post("/test", response_model=LlmTestOut)
def test_llm_settings(payload: LlmTestIn | None = None,
                      actor: User = Depends(require("manage_llm")),
                      db: Session = Depends(get_db)):
    cfg = llm.get_config(db)
    overrides = payload.model_dump(exclude_none=True) if payload else {}
    test_cfg = dict(cfg)
    for key in ("provider", "base_url", "model", "timeout_s"):
        if key in overrides:
            test_cfg[key] = overrides[key]
    if test_cfg.get("base_url"):
        test_cfg["base_url"] = str(test_cfg["base_url"]).strip().rstrip("/")
    if overrides.get("api_key"):
        test_cfg["api_key_enc"] = encrypt_secret(overrides["api_key"])
    if not test_cfg.get("base_url") or not test_cfg.get("model"):
        raise AppError("LLM_NOT_CONFIGURED", "Задайте endpoint и идентификатор модели", 409)

    res = llm.run_connection_test(test_cfg)
    saved_matches = (bool(cfg)
                     and all(cfg.get(k) == test_cfg.get(k) for k in ("provider", "base_url", "model", "timeout_s"))
                     and not overrides.get("api_key"))
    if saved_matches:
        cfg["last_test"] = {
            "at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "ok": res["ok"], "code": res["code"], "message": res["message"], "ms": res["duration_ms"],
        }
        set_setting(db, llm.LLM_SETTING_KEY, cfg, actor.id)
    log_event(db, "llm.tested", actor_user_id=actor.id,
              outcome="success" if res["ok"] else "failure",
              error_code=None if res["ok"] else res["code"], duration_ms=res["duration_ms"],
              payload={"model": test_cfg.get("model"), "base_url": test_cfg.get("base_url")})
    db.commit()
    return LlmTestOut(**res)

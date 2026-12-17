from pydantic import BaseModel, Field, field_validator

PROVIDERS = ("ollama", "vllm", "openai_compatible")


def _check_provider(v: str) -> str:
    if v not in PROVIDERS:
        raise ValueError(f"Провайдер должен быть одним из: {', '.join(PROVIDERS)}")
    return v


def _check_url(v: str) -> str:
    v = v.strip().rstrip("/")
    if not (v.startswith("http://") or v.startswith("https://")):
        raise ValueError("base_url должен начинаться с http:// или https://")
    return v


class LlmConfigIn(BaseModel):
    provider: str = "ollama"
    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    temperature: float = Field(default=0.1, ge=0, le=2)
    timeout_s: int = Field(default=60, ge=5, le=600)
    max_tokens: int = Field(default=1024, ge=64, le=8192)
    api_key: str | None = None
    clear_api_key: bool = False
    is_active: bool = True

    @field_validator("provider")
    @classmethod
    def _p(cls, v: str) -> str:
        return _check_provider(v)

    @field_validator("base_url")
    @classmethod
    def _u(cls, v: str) -> str:
        return _check_url(v)


class LlmConfigOut(BaseModel):
    provider: str
    base_url: str
    model: str
    temperature: float
    timeout_s: int
    max_tokens: int
    is_active: bool
    has_api_key: bool
    configured: bool
    last_test_at: str | None = None
    last_test_ok: bool | None = None
    last_test_code: str | None = None
    last_test_message: str | None = None
    last_test_ms: int | None = None


class LlmTestIn(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    timeout_s: int | None = Field(default=None, ge=5, le=600)
    api_key: str | None = None

    @field_validator("provider")
    @classmethod
    def _p(cls, v: str | None) -> str | None:
        return _check_provider(v) if v is not None else v

    @field_validator("base_url")
    @classmethod
    def _u(cls, v: str | None) -> str | None:
        return _check_url(v) if v is not None else v


class LlmTestOut(BaseModel):
    ok: bool
    code: str
    message: str
    duration_ms: int
    models: list[str] = []

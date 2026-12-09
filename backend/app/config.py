from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every value can be set through an environment variable named
    CROSSSIGHT_<FIELD> (e.g. CROSSSIGHT_DATABASE_URL) or a local .env file. The prefix avoids
    clashes with variables other tools set. Secrets never live in code."""

    model_config = SettingsConfigDict(env_prefix="CROSSSIGHT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://crosssight:crosssight@localhost:5432/crosssight"

    # Claude. Credentials come from ANTHROPIC_API_KEY (or an `ant auth login` profile);
    # they are read by the Anthropic SDK directly and never stored by CrossSight.
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "high"
    claude_max_tokens: int = 16000
    analysis_enabled: bool = True

    # Parsing / evidence limits
    max_upload_bytes: int = 50 * 1024 * 1024
    evidence_context_lines: int = 3
    max_evidence_items: int = 300

    # Similar-incident lookup
    similarity_threshold: float = 0.35
    similar_limit: int = 5

    cors_origins: str = "http://localhost:3000"

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, v: str) -> str:
        # Hosting providers (Render, Heroku-style) hand out postgres:// or postgresql:// URLs.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @field_validator("cors_origins")
    @classmethod
    def _add_scheme(cls, v: str) -> str:
        # Accept bare hostnames (e.g. Render's RENDER_EXTERNAL_HOSTNAME) and assume https.
        origins = [o.strip() for o in v.split(",") if o.strip()]
        return ",".join(o if "://" in o else f"https://{o}" for o in origins)


@lru_cache
def get_settings() -> Settings:
    return Settings()

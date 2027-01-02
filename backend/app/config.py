from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

NEON_HOST_SUFFIX = ".neon.tech"


class Settings(BaseSettings):
    """Runtime configuration. Every value can be set through an environment variable named
    CROSSSIGHT_<FIELD> (e.g. CROSSSIGHT_DATABASE_URL) or a local .env file. The prefix avoids
    clashes with variables other tools set. Secrets never live in code."""

    model_config = SettingsConfigDict(env_prefix="CROSSSIGHT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://crosssight:crosssight@localhost:5432/crosssight"

    # Claude. The key comes from ANTHROPIC_API_KEY (environment or .env, no CROSSSIGHT_ prefix). When
    # it is empty the Anthropic SDK looks for an `ant auth login` profile. Never stored or logged.
    anthropic_api_key: str = Field(default="", validation_alias="ANTHROPIC_API_KEY", repr=False)
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "high"
    claude_max_tokens: int = 16000
    analysis_enabled: bool = True
    # Re-investigations an engineer can start from feedback on one incident ("this fix was wrong").
    # Each is a full Claude call; feedback is still recorded once the limit is reached.
    feedback_max_reinvestigations: int = 5

    # Monthly Claude token budget per tenant for investigations people start (uploads, re-runs and
    # re-investigations from feedback; input + output tokens). 0 = never. Automatic investigations
    # and the assistant have their own budgets below.
    manual_analysis_monthly_tokens: int = 2_000_000

    # Parsing / evidence limits
    max_upload_bytes: int = 50 * 1024 * 1024
    # Mapping exports are kept for good (they are the originals repairs start from). Space they may
    # take per tenant, after compression. 0 = do not keep any.
    mapping_storage_mb_per_tenant: int = 100
    evidence_context_lines: int = 3
    max_evidence_items: int = 300

    # Similar-incident lookup
    similarity_threshold: float = 0.35
    similar_limit: int = 5

    cors_origins: str = "http://localhost:3000"
    # Requests per minute for one signed-in person, or for one address without a sign-in. 0 turns the limit off.
    api_rate_per_minute: int = 300

    # AI Assistant: default monthly token budget per tenant (input + output tokens), overridable
    # per tenant by a Super Administrator. 0 turns the assistant off for tenants without their own limit.
    assistant_monthly_tokens: int = 500_000
    assistant_max_records: int = 15

    # --- Automatic ingestion (ETL servers push failure logs) ----------------------------------
    # Largest log accepted from an ETL server. Sender scripts keep the head and tail of bigger logs.
    ingest_max_bytes: int = 10 * 1024 * 1024
    # Accepted requests per ingestion token per minute (counted in the database, so it holds
    # across restarts and instances).
    ingest_rate_per_minute: int = 30
    # Monthly Claude token budget per tenant for investigations started automatically (input +
    # output tokens). One investigation typically uses 10k-40k tokens. 0 = never analyse
    # automatically (incidents are still created and wait for a person to press Analyse).
    auto_analysis_monthly_tokens: int = 1_000_000
    # A pushed failure with the same error fingerprint as an incident analysed (or being analysed)
    # within this many hours is linked to it instead of being sent to Claude again.
    ingest_dedupe_hours: int = 24
    # Transient Claude failures (rate limit, overload, network) are retried this many times in all,
    # with growing waits starting at ingest_retry_base_seconds.
    ingest_max_attempts: int = 5
    ingest_retry_base_seconds: int = 60
    # Runs queued investigations inside the API process. Turn off only to run them elsewhere.
    ingest_worker_enabled: bool = True
    ingest_worker_poll_seconds: int = 15
    # IICS automatic import: activity log entries read per poll (newest first).
    iics_poll_rows: int = 200

    # JSON price overrides for the AI cost estimate, see app/services/pricing.py.
    ai_prices: str = ""

    # --- Authentication -------------------------------------------------------------------
    # Signs access tokens. Set a long random value in every real deployment; when it is empty
    # a random key is generated at start-up, so every restart signs everyone out.
    secret_key: str = ""
    access_token_minutes: int = 480
    password_min_length: int = 12
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    local_login_enabled: bool = True

    # Self-registration: anyone can ask for an account from the sign-in page. The request waits
    # until a Super Administrator approves it and chooses the tenant and role; until then the
    # person can see nothing. Limits are counted in the database (audit log), not in memory.
    self_registration_enabled: bool = True
    registration_per_ip_per_hour: int = 5
    registration_per_hour: int = 30  # all addresses together; also caps spoofed-address floods
    registration_max_pending: int = 100  # new requests are refused while this many wait

    # --- Outgoing e-mail (password reset links) ------------------------------------------------
    # "resend" (default) sends over HTTPS, which works on Render's free plan (it blocks SMTP ports);
    # "smtp" works anywhere outbound SMTP is allowed (paid Render instances, your own server).
    # Until the API key and sender are set, "Forgot password" tells people to ask an administrator.
    email_provider: str = "resend"
    email_api_key: str = ""  # Resend API key (re_...)
    email_from: str = ""  # sender on a domain verified in Resend, e.g. no-reply@yourcompany.com
    email_from_name: str = "CrossSight"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_security: str = "starttls"  # starttls (port 587) | ssl (port 465) | none (local test servers only)

    # Forgot password. Links are single-use and stop working after password_reset_minutes. Limits
    # are counted from the audit log (survive restarts), per hour.
    password_reset_minutes: int = 30
    password_reset_per_ip_per_hour: int = 5  # reset-link requests from one address
    password_reset_per_email_per_hour: int = 3  # reset-link requests for one e-mail
    password_reset_per_hour: int = 60  # all reset-link requests together
    password_reset_attempts_per_ip_per_hour: int = 10  # tries at setting the new password
    password_reset_attempts_per_email_per_hour: int = 5

    # First Super Administrator, created at start-up only while no Super Administrator exists.
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""

    # Where the browser UI lives; SSO sends users back here. Defaults to the first CORS origin.
    frontend_url: str = ""

    # SSO through any OpenID Connect provider (Microsoft Entra ID, Google Workspace, Okta,
    # Auth0, Keycloak...). Enabled when issuer, client id and client secret are all set.
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = ""  # https://<api host>/api/auth/oidc/callback
    oidc_scopes: str = "openid email profile"
    oidc_display_name: str = "Single sign-on"

    # --- Encryption at rest -------------------------------------------------------------------
    # Encrypts connector credentials stored in the database. Any long random string; several
    # comma-separated values allow key rotation (the first encrypts, all decrypt). Losing it
    # makes stored credentials unreadable; they must then be entered again.
    encryption_key: str = ""

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_client_secret)

    @property
    def ui_url(self) -> str:
        url = self.frontend_url or self.cors_origins.split(",")[0]
        url = url.strip()
        if url and "://" not in url:
            url = f"https://{url}"
        return url.rstrip("/")

    @field_validator("anthropic_api_key")
    @classmethod
    def _clean_key(cls, v: str) -> str:
        # Hosting dashboards keep pasted quotes, spaces and line breaks; Anthropic then answers 401.
        return v.strip().strip("\"'").strip()

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, v: str) -> str:
        # Hosting providers (Neon, Render, Heroku-style) hand out postgres:// or postgresql:// URLs.
        v = v.strip()
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                v = "postgresql+psycopg://" + v[len(prefix):]
        # Neon only accepts TLS. Its connection strings say so; add it if that part was cut off,
        # because libpq's default would fall back to an unencrypted attempt.
        url = make_url(v)
        if (url.host or "").endswith(NEON_HOST_SUFFIX) and "sslmode" not in url.query:
            v = url.update_query_dict({"sslmode": "require"}).render_as_string(hide_password=False)
        return v

    @property
    def database_pooled(self) -> bool:
        """True for Neon's pooled endpoint (PgBouncer in transaction mode)."""
        host = make_url(self.database_url).host or ""
        return host.endswith(NEON_HOST_SUFFIX) and host.split(".")[0].endswith("-pooler")

    @property
    def migration_database_url(self) -> str:
        """Schema migrations need a direct connection, so a pooled Neon address is swapped for the
        direct one of the same endpoint (the same host name without "-pooler")."""
        if not self.database_pooled:
            return self.database_url
        url = make_url(self.database_url)
        endpoint, _, domain = url.host.partition(".")
        return url.set(host=f"{endpoint.removesuffix('-pooler')}.{domain}").render_as_string(hide_password=False)

    @field_validator("cors_origins")
    @classmethod
    def _add_scheme(cls, v: str) -> str:
        # Accept bare hostnames (e.g. Render's RENDER_EXTERNAL_HOSTNAME) and assume https.
        origins = [o.strip() for o in v.split(",") if o.strip()]
        return ",".join(o if "://" in o else f"https://{o}" for o in origins)


@lru_cache
def get_settings() -> Settings:
    return Settings()

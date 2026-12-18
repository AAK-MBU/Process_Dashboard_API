"""Application configuration."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.version import __version__


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application settings
    APP_NAME: str = "Process Dashboard API"
    APP_VERSION: str = Field(default=__version__)
    APP_DESCRIPTION: str = "API for process dashboard and monitoring"
    DEBUG: bool = Field(default=False)

    # API settings
    API_V1_PREFIX: str = "/api/v1"
    API_V2_PREFIX: str = "/api/v2"

    # Database settings - Full connection string
    DATABASE_URL: str | None = Field(default=None, description="Full database connection URL")

    # Database settings - Individual components
    DATABASE_HOST: str = Field(default="localhost")
    DATABASE_PORT: int = Field(default=1433)
    DATABASE_NAME: str = Field(default="process_visualization_db")
    DATABASE_USER: str = Field(default="sa")
    DATABASE_PASSWORD: str = Field(default="YourStrong@Passw0rd")

    # CORS settings
    CORS_ORIGINS: list[str] = Field(default=["http://localhost:3000", "http://localhost:8080"])

    # Token Authentication
    API_TOKEN: str = Field(
        default="your-secret-token-change-in-production",
        description="Static API token for authentication",
    )

    # Rerun adapter settings
    RERUN_ADAPTER_TYPE: str = Field(
        default="automation_server",
        description="Default adapter type for rerunning process steps",
    )

    # Automation server (ATS) settings
    AUTOMATION_SERVER_URL: str | None = Field(
        default=None,
        description="URL of the automation server for rerun operations",
    )

    AUTOMATION_SERVER_TOKEN: str | None = Field(
        default=None,
        description=("Token for authenticating with the automation server for rerun operations"),
    )

    # Database: create missing tables at startup (fresh dev databases). Deployments
    # migrate with `alembic upgrade head` before start and may switch this off.
    DB_CREATE_ALL: bool = Field(default=True)

    # --- API v2 ---------------------------------------------------------------
    # The BFF's public key (PEM) for verifying X-User-Assertion (ES256), inline or as a file.
    BFF_ASSERTION_PUBLIC_KEY: str | None = Field(default=None)
    BFF_ASSERTION_PUBLIC_KEY_FILE: str | None = Field(default=None)
    # Tests only: accept X-AZ-Ident instead of X-User-Assertion.
    V2_ALLOW_PLAIN_AZ_IDENT: bool = Field(default=False)

    # HS256 secret for signing action refs, and how long a ref is valid.
    ACTION_REF_SECRET: str | None = Field(default=None)
    ACTION_REF_TTL_SECONDS: int = Field(default=1800)

    # Spiff Arena: a static bearer token, a service account API key, or client credentials.
    SPIFF_URL: str | None = Field(default=None)
    SPIFF_TOKEN: str | None = Field(default=None)
    # A Spiff service account's API key, sent as the SpiffWorkflow-Api-Key header.
    SPIFF_API_KEY: str | None = Field(default=None)
    SPIFF_CLIENT_ID: str | None = Field(default=None)
    SPIFF_CLIENT_SECRET: str | None = Field(default=None)
    SPIFF_TOKEN_URL: str | None = Field(default=None)
    SPIFF_TIMEOUT_SECONDS: float = Field(default=10.0)
    # Sent to Spiff in every start message: the service account's user name (models put it
    # in lane_owners next to the chosen person) and the Workflow app's base URL (for links).
    SPIFF_SERVICE_ACCOUNT: str = Field(default="procesoverblik_api@bootstrap")
    WORKFLOW_APP_URL: str | None = Field(default=None)

    # Case systems. SBSYS_CASE_REF_KIND decides what {case_ref} in PUT /cases/sbsys/{case_ref}
    # is: the SBSYS sag id ("sag_id") or the case number ("sagsnummer").
    SBSYS_CASE_REF_KIND: str = Field(default="sag_id")
    # Which CaseSystemClient answers for SBSYS: "sbsys" (the team's api-sbsys-client, set up
    # with its own SBSYS_BASE_URL, SBSYS_TOKEN_URL, SBSYS_CLIENT_ID, ... variables) or
    # "testdata" (the mock_case_system_case table).
    SBSYS_CLIENT: str = Field(default="testdata")
    # Case principals (caseworker, persons and security groups) are fetched again from the
    # case system when a case or a run on it is accessed and the stored ones are older than
    # this. 0 = on every access.
    CASE_PRINCIPALS_MAX_AGE_SECONDS: int = Field(default=0)

    # Lookup of a user's security groups (az-ident -> groups): "sbsys" (GET
    # /api/bruger/information through api-sbsys-client) or "testdata" (mock_security_group_member).
    GROUP_DIRECTORY_CLIENT: str = Field(default="testdata")
    # The groups found at login hold until the next login. As a safety net they also expire
    # every night at this local time (Europe/Copenhagen), like the BFF's session cookie.
    GROUP_CACHE_DAILY_EXPIRY: str = Field(default="00:00", pattern=r"^\d{2}:\d{2}$")

    # Spiff Arena event stream (TCP listener, see app/integrations/spiff_events.py)
    SPIFF_EVENTS_ENABLED: bool = Field(
        default=False,
        description="Start the TCP listener for Spiff's event stream with the API",
    )
    SPIFF_EVENTS_HOST: str = Field(default="0.0.0.0", description="Address the listener binds")
    SPIFF_EVENTS_PORT: int = Field(default=9020, description="TCP port of the listener")
    SPIFF_EVENTS_ALLOWED_HOSTS: list[str] = Field(
        default=[],
        description="Host names or IPs allowed to connect (JSON array); empty allows all",
    )
    SPIFF_EVENTS_BUFFER_SIZE: int = Field(
        default=2000, description="Events kept in memory for the admin endpoint"
    )
    SPIFF_EVENTS_CAPTURE_FILE: str | None = Field(
        default=None, description="Optional JSONL file every received event is appended to"
    )
    SPIFF_EVENTS_RETENTION_DAYS: int = Field(
        default=90, description="Days events are kept in spiff_event; 0 keeps them forever"
    )
    # Reconciliation against Spiff's task-info for runs with open steps (0 = off). Runs once
    # shortly after start-up and then at this interval. Needs SPIFF_URL.
    SPIFF_RECONCILE_INTERVAL_SECONDS: int = Field(default=300)
    SPIFF_RECONCILE_BATCH_SIZE: int = Field(default=200)

    # --- Notifications (mail via SMTP, see app/services/notifications.py) ---------------
    NOTIFICATIONS_ENABLED: bool = Field(default=False)
    MAIL_SENDER: str | None = Field(default=None)
    SMTP_SERVER: str | None = Field(default=None)
    SMTP_PORT: int = Field(default=25)
    # All mails go to this address instead (dev/test); the body names the real recipient.
    NOTIFY_REDIRECT_TO: str | None = Field(default=None)
    # az-ident -> "<ident>@<domain>". Unset: a person's address cannot be found and the
    # message fails.
    NOTIFY_EMAIL_DOMAIN: str | None = Field(default=None)
    NOTIFY_SEND_INTERVAL_SECONDS: int = Field(default=30)
    NOTIFY_MAX_ATTEMPTS: int = Field(default=5)
    NOTIFY_RETRY_BASE_SECONDS: int = Field(default=60)
    # Local time (Europe/Copenhagen) the daily deadline job (due_soon/overdue) runs.
    NOTIFY_DEADLINE_TIME: str = Field(default="07:00", pattern=r"^\d{2}:\d{2}$")


# Global settings instance
settings = Settings()

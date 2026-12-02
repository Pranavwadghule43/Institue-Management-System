from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    app_name: str = "IMS API"
    api_v1_prefix: str = "/api/v1"
    database_url: str
    frontend_origin: str = "http://127.0.0.1:5173"
    institute_timezone: str = "Asia/Kolkata"
    file_storage_root: str = "./storage"
    max_upload_mb: int = 5
    log_level: str = "INFO"
    expose_docs: bool | None = None  # default: on outside production

    # Security seam (owned by the security developer; values must be agreed with them)
    session_hours: int = 12
    session_idle_minutes: int = 30
    login_max_attempts: int = 5
    login_lock_minutes: int = 15  # longest wait after repeated wrong passwords (the wait grows from login_wait_seconds)
    login_wait_seconds: int = 30
    password_hash_n: int = 2**17  # scrypt cost (OWASP: N=2^17, r=8, p=1 -> 128 MiB per hash)
    password_hash_parallel: int = 2  # at most this many hashes at once, so sign-in floods can't exhaust memory
    # Data-encryption key (Fernet, urlsafe base64, 32 bytes) for uploaded documents. 25 Nov 2026 (DPDP, Aadhaar removed):
    # IMS no longer collects Aadhaar, so the key is now named DATA_ENC_KEY; the old name AADHAAR_ENC_KEY is still read so
    # existing servers keep working and older encrypted files stay readable. AADHAAR_HASH_KEY is no longer used.
    data_enc_key: str | None = Field(None, validation_alias=AliasChoices("data_enc_key", "aadhaar_enc_key"))
    # Admin password recovery by email (2 Dec 2026): Gmail SMTP on port 587 with STARTTLS and a Gmail App Password.
    # Keep SMTP_PASSWORD only in the server's environment / env file, never in Git.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str = ""                      # the Gmail address that sends
    smtp_password: SecretStr = SecretStr("")     # its 16-character Gmail App Password
    smtp_from_email: str = ""                    # default: SMTP_USERNAME
    smtp_from_name: str = "Updaate Computers IMS"
    smtp_timeout_seconds: int = 20
    password_reset_minutes: int = 15             # how long a reset link works
    # The web address put in reset links. Default: the first FRONTEND_ORIGIN. Must be https:// in production.
    app_public_url: str = ""
    whatsapp_enabled: bool = False
    whatsapp_access_token: SecretStr = SecretStr("")
    whatsapp_app_secret: SecretStr = SecretStr("")
    whatsapp_verify_token: SecretStr = SecretStr("")
    whatsapp_phone_number_id: str = ""
    whatsapp_graph_version: str = ""
    whatsapp_receipt_template: str = ""
    whatsapp_bill_template: str = ""
    whatsapp_template_language: str = "en"
    whatsapp_pdf_font: str = ""

    @property
    def production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def docs_enabled(self) -> bool:
        return (not self.production) if self.expose_docs is None else self.expose_docs

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.frontend_origin.split(",") if o.strip()]

    @property
    def public_url(self) -> str:
        return (self.app_public_url or (self.origins[0] if self.origins else "")).rstrip("/")

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_username and self.smtp_password.get_secret_value())

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.institute_timezone)


settings = Settings()

def production_problems(s: Settings) -> list[str]:
    """Settings that make a production server unsafe (23 Nov security patch SEC-08). Empty list = OK."""
    problems = [] if s.data_enc_key else ["set DATA_ENC_KEY (documents are encrypted with it)"]
    for origin in s.origins:
        host = origin.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
        if not origin.lower().startswith("https://") or host in ("localhost", "127.0.0.1", "0.0.0.0"):
            problems.append(f"FRONTEND_ORIGIN must be the real https:// web address (got {origin})")
    if not s.origins:
        problems.append("set FRONTEND_ORIGIN to the real https:// web address")
    if s.expose_docs:
        problems.append("EXPOSE_DOCS must be off in production")
    if not s.public_url.lower().startswith("https://"):
        problems.append(f"APP_PUBLIC_URL (address used in password reset links) must be https:// (got {s.public_url or 'nothing'})")
    if not s.smtp_configured:
        problems.append("set SMTP_USERNAME and SMTP_PASSWORD (Gmail App Password): Admin password recovery emails need them")
    elif s.smtp_port != 587:
        problems.append("SMTP_PORT must be 587 (STARTTLS)")
    if not 5 <= s.password_reset_minutes <= 60:
        problems.append("PASSWORD_RESET_MINUTES must be between 5 and 60")
    if s.password_hash_n < 2**17:
        problems.append("PASSWORD_HASH_N must be at least 131072 in production")
    db = s.database_url.lower()
    local_db = any(h in db for h in ("@localhost", "@127.0.0.1", "host=/", "@/"))
    if not local_db and "sslmode=verify-full" not in db:
        problems.append("DATABASE_URL must end with ?sslmode=verify-full&sslrootcert=<CA file> (SEC-13)")
    return problems


if settings.production:  # fail fast instead of discovering an unsafe setting after go-live
    if problems := production_problems(settings):
        raise RuntimeError("Production start refused: " + "; ".join(problems))

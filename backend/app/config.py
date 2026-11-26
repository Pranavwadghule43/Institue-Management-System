import os
from urllib.parse import parse_qs, urlsplit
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

    # Database pool (Gate 4). Per PROCESS: Passenger may run several processes, each with its own pool, so the most
    # connections one deployment can open is processes x (db_pool_size + db_max_overflow). Validated; a bad value stops
    # the start instead of silently using a default.
    db_pool_size: int = Field(2, ge=1, le=10)
    db_max_overflow: int = Field(1, ge=0, le=10)
    db_pool_timeout: float = Field(30, ge=1, le=300)     # seconds to wait for a free pooled connection
    db_pool_recycle: int = Field(300, ge=60, le=3600)    # seconds; replace connections before the pooler drops idle ones
    db_pool_pre_ping: bool = True                        # test a pooled connection before each use (stale-connection recovery)
    db_connect_timeout: int = Field(10, ge=2, le=60)     # seconds; passed to libpq as connect_timeout
    # CA file for sslmode=verify-full. Optional when DATABASE_URL already has sslrootcert=; when both are set they must match.
    db_sslrootcert: str | None = None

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
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.institute_timezone)

    @property
    def database_is_local(self) -> bool:
        host = (urlsplit(self.database_url.replace("+psycopg", "", 1)).hostname or "").lower()
        return host in ("", "localhost", "127.0.0.1", "::1")

    def database_tls(self) -> dict:
        """sslmode / sslrootcert as they will reach libpq (URL query; db_sslrootcert fills in the CA file)."""
        query = {k.lower(): v[-1] for k, v in parse_qs(urlsplit(self.database_url).query).items()}
        out = {k: query[k] for k in ("sslmode", "sslrootcert") if k in query}
        if self.db_sslrootcert:
            out.setdefault("sslrootcert", self.db_sslrootcert)
        return out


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
    if s.password_hash_n < 2**17:
        problems.append("PASSWORD_HASH_N must be at least 131072 in production")
    problems += database_tls_problems(s)
    return problems


def database_tls_problems(s: Settings) -> list[str]:
    """Remote database: only verify-full with a readable CA file, given consistently. Never weaker (SEC-13, Gate 4)."""
    if s.database_is_local:
        return []
    tls, problems = s.database_tls(), []
    if tls.get("sslmode") != "verify-full":
        problems.append("DATABASE_URL must use sslmode=verify-full (SEC-13); require/prefer/allow/disable are refused")
    cert = tls.get("sslrootcert")
    if not cert:
        problems.append("set the Supabase CA file: sslrootcert=<file> in DATABASE_URL, or DB_SSLROOTCERT")
    elif cert.lower() == "system" or not os.path.isabs(cert):
        problems.append("the CA file (sslrootcert) must be an absolute path to the Supabase CA certificate, not 'system'")
    elif not os.path.isfile(cert) or not os.access(cert, os.R_OK):
        problems.append(f"the CA file {cert} does not exist or cannot be read")
    if s.db_sslrootcert and cert and os.path.normcase(s.db_sslrootcert) != os.path.normcase(cert):
        problems.append("DB_SSLROOTCERT and the sslrootcert in DATABASE_URL differ")
    for var, weak in (("PGSSLMODE", True), ("PGSSLROOTCERT", False)):
        value = os.environ.get(var)
        if value and weak and value.lower() != "verify-full":
            problems.append(f"{var}={value} in the environment is weaker than verify-full; remove it or set verify-full")
    return problems


if settings.production:  # fail fast instead of discovering an unsafe setting after go-live
    if problems := production_problems(settings):
        raise RuntimeError("Production start refused: " + "; ".join(problems))

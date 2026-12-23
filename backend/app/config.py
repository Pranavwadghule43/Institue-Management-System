import os
import stat
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from dotenv import dotenv_values
from pydantic import AliasChoices, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import db_target

# Gate 5A T1: the settings file is never chosen by the current working directory. It is, in this order:
#   * IMS_ENV_FILE=<absolute path>  (production: required; the Passenger startup file sets it to <app root>/.env);
#   * IMS_ENV_FILE=none             (no file at all: settings come only from the environment, e.g. the test suites);
#   * unset, development only: backend/.env next to this package, if it exists (never the folder you started in).
ENV_FILE_VAR = "IMS_ENV_FILE"
DEFAULT_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
_AMBIGUOUS_KEYS = ("DATABASE_URL", "APP_ENV")


class ConfigurationError(RuntimeError):
    """A missing, ambiguous or unsafe configuration. Messages never contain secret values or connection strings."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_env: str = "development"
    app_name: str = "IMS API"
    api_v1_prefix: str = "/api/v1"
    database_url: str
    frontend_origin: str = "http://127.0.0.1:5173"
    institute_timezone: str = "Asia/Kolkata"
    file_storage_root: str = "./storage"
    max_upload_mb: int = 5
    student_photo_max_mb: int = Field(2, ge=1, le=10)  # Module 03; the browser shrinks photos before it sends them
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
    # Gate 5A T2 runtime identity: the ONE restricted role the API may run as. "ims_api" on Supabase; on cPanel
    # PostgreSQL the account prefix is mandatory (e.g. knowit_ims_api). Only the name is configurable: every identity
    # rule in app/db_identity.py applies unchanged to whatever role is named here.
    db_runtime_role: str = Field("ims_api", pattern=r"^[a-z_][a-z0-9_]{0,62}$")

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

    # Forgotten password by email (21 Dec 2026, replaces the recovery key). Gmail SMTP with an App Password (never the
    # account's normal password). Reset links are only sent once SMTP_HOST and SMTP_FROM_EMAIL are set. The SMTP password
    # belongs in the private settings file or a secret manager, never in Git, chat or logs.
    smtp_host: str = ""
    smtp_port: int = Field(587, ge=1, le=65535)  # 587 = STARTTLS (Gmail), 465 = TLS from the start
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from_email: str = ""
    smtp_from_name: str = "IMS"
    smtp_timeout: float = Field(15, ge=2, le=60)
    # Safety net for development and testing: when set, mail goes ONLY to these addresses (comma-separated).
    smtp_allowed_recipients: str = ""
    # The web app's address; the link is <this>/#/reset-password?token=... (the token stays in the browser's # part).
    password_reset_base_url: str = ""
    password_reset_token_minutes: int = Field(20, ge=5, le=60)

    @property
    def mail_enabled(self) -> bool:
        return bool(self.smtp_host.strip() and self.smtp_from_email.strip())

    @property
    def mail_allowed_recipients(self) -> frozenset[str]:
        return frozenset(a.strip().lower() for a in self.smtp_allowed_recipients.split(",") if a.strip())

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
        # Every host libpq would contact (multi-host, host=/hostaddr=/service= in the query, PGHOST when the URL has none).
        return db_target.is_local(self.database_url)

    def database_tls(self) -> dict:
        """sslmode / sslrootcert as they will reach libpq (URL query; db_sslrootcert fills in the CA file)."""
        query = {k.lower(): v[-1] for k, v in parse_qs(urlsplit(self.database_url).query).items()}
        out = {k: query[k] for k in ("sslmode", "sslrootcert") if k in query}
        if self.db_sslrootcert:
            out.setdefault("sslrootcert", self.db_sslrootcert)
        return out


def resolve_env_file(environ=None) -> tuple[Path | None, bool]:
    """(settings file or None, given explicitly?). Raises ConfigurationError for a bad IMS_ENV_FILE."""
    env = os.environ if environ is None else environ
    raw = (env.get(ENV_FILE_VAR) or "").strip()
    if not raw:
        return (DEFAULT_ENV_FILE if DEFAULT_ENV_FILE.is_file() else None), False
    if raw.lower() == "none":
        return None, True
    p = Path(raw)
    if not p.is_absolute():
        raise ConfigurationError(f"{ENV_FILE_VAR} must be an absolute path to the settings file")
    if not p.is_file():
        raise ConfigurationError(f"{ENV_FILE_VAR} names a settings file that does not exist or is not a file: {p}")
    return p, True


def load_settings(environ=None) -> Settings:
    """Settings from the environment plus the one resolved settings file. Fails safely (ConfigurationError, no secret
    values) when the configuration is missing, invalid or ambiguous."""
    env = os.environ if environ is None else environ
    env_file, explicit = resolve_env_file(env)
    if env_file is not None:
        file_values = {k.upper(): v for k, v in dotenv_values(env_file).items() if v is not None}
        for key in _AMBIGUOUS_KEYS:  # the environment would silently win over the file: refuse instead of guessing
            if key in file_values and env.get(key) not in (None, file_values[key]):
                raise ConfigurationError(f"{key} is set both in the environment and in {env_file} with different values; "
                                         f"remove one, or set {ENV_FILE_VAR}=none to use the environment only")
    try:
        s = Settings(_env_file=env_file)
    except ValidationError as e:
        fields = sorted({".".join(str(p) for p in err["loc"]).upper() for err in e.errors()})
        raise ConfigurationError(f"configuration missing or invalid: {', '.join(fields)} "
                                 f"(settings file: {env_file or 'none'})") from None
    if s.production:
        if not explicit or env_file is None:
            raise ConfigurationError(f"production needs {ENV_FILE_VAR}=<absolute path of the private settings file>; "
                                     "the implicit backend/.env and environment-only settings are not used in production")
        if os.name == "posix" and stat.S_IMODE(env_file.stat().st_mode) & 0o077:
            raise ConfigurationError(f"{env_file} must be readable by this account only (chmod 600)")
    return s


def database_target_problems(s: Settings, environ=None) -> list[str]:
    """Gate 5A T1: outside production only a local database, unless the owner authorized a remote one for this run.
    Checked before the engine exists, i.e. before the first connection."""
    if s.production:
        return []
    remote = db_target.remote_hosts(s.database_url, environ)
    if not remote or db_target.remote_authorized(environ):
        return []
    return [f"DATABASE_URL points to a remote database ({', '.join(remote)}) while APP_ENV={s.app_env}. Local development "
            "and tests use a local PostgreSQL. A remote database needs the project owner's explicit approval and "
            f"{db_target.AUTH_VAR}=OWNER-APPROVED:<reference> set for this run"]


settings = load_settings()
if _target := database_target_problems(settings):
    raise ConfigurationError("Start refused: " + "; ".join(_target))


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
    if s.db_runtime_role == "postgres" or s.db_runtime_role.startswith("pg_"):
        problems.append("DB_RUNTIME_ROLE must name the restricted runtime role, not a server or built-in role")
    if s.password_hash_n < 2**17:
        problems.append("PASSWORD_HASH_N must be at least 131072 in production")
    if s.mail_enabled and not s.password_reset_base_url.lower().startswith("https://"):
        problems.append("PASSWORD_RESET_BASE_URL must be the real https:// web address when SMTP is set")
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

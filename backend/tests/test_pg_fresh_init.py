"""cPanel PostgreSQL fresh init (30 Nov 2026): configurable runtime role name and the full IPv4/IPv6 loopback range.
The identity rules themselves are unchanged (test_gate5a_security.py)."""
import pytest
from pydantic import ValidationError

from app import db_target
from app.config import Settings, production_problems
from app.db_identity import identity_problems

LOCAL_TLS = {"remote": False, "ssl_in_use": False, "sslmode": "prefer", "sslrootcert": None}
REMOTE_NO_TLS = {"remote": True, "ssl_in_use": False, "sslmode": "prefer", "sslrootcert": None}


def row(name, **kw):
    base = dict(current_user=name, session_user=name, rolsuper=False, rolbypassrls=False, rolcreatedb=False,
                rolcreaterole=False, rolreplication=False, member_of=[], owned_objects=0, owns_database=False,
                owns_public_schema=False)
    return base | kw


@pytest.mark.parametrize("host", ["127.0.0.200", "127.0.0.1", "127.255.0.9", "::1", "[::1]", "localhost", "", "/var/run/postgresql"])
def test_loopback_and_socket_are_local(host):
    assert db_target.host_is_local(host)


@pytest.mark.parametrize("host", ["128.0.0.1", "69.57.172.78", "10.0.0.5", "localhost.example.com", "127.0.0.1.nip.io",
                                  "aws-0-ap-southeast-2.pooler.supabase.com", "::ffff:8.8.8.8", "0.0.0.0"])
def test_other_hosts_stay_remote(host):
    assert not db_target.host_is_local(host)


def test_cpanel_local_url_is_local_and_supabase_is_not():
    assert db_target.is_local("postgresql+psycopg://knowit_ims_api:x@127.0.0.200:5432/knowit_ims", {})
    assert db_target.is_local("postgresql+psycopg://knowit_ims_api:x@localhost/knowit_ims", {})
    assert not db_target.is_local("postgresql+psycopg://ims_api.ref:x@aws-0-ap-southeast-2.pooler.supabase.com:5432/postgres", {})


def test_runtime_role_default_and_cpanel_name():
    assert Settings(database_url="postgresql://x@127.0.0.1/db").db_runtime_role == "ims_api"
    assert Settings(database_url="postgresql://x@127.0.0.1/db", db_runtime_role="knowit_ims_api").db_runtime_role == "knowit_ims_api"


@pytest.mark.parametrize("bad", ["", "Knowit_ims_api", "ims-api", "ims_api;drop", "a" * 64, "1ims"])
def test_runtime_role_name_validated(bad):
    with pytest.raises(ValidationError):
        Settings(database_url="postgresql://x@127.0.0.1/db", db_runtime_role=bad)


@pytest.mark.parametrize("bad", ["postgres", "pg_read_all_data"])
def test_production_refuses_server_roles_as_runtime(bad):
    s = Settings(database_url="postgresql://x@127.0.0.1/db", db_runtime_role=bad, app_env="production")
    assert any("DB_RUNTIME_ROLE" in p for p in production_problems(s))


def test_identity_rules_apply_to_the_configured_name():
    assert identity_problems(row("knowit_ims_api"), LOCAL_TLS, "knowit_ims_api") == []
    assert identity_problems(row("ims_api"), LOCAL_TLS, "knowit_ims_api")            # a different role is refused
    assert identity_problems(row("knowit_ims_owner", owns_database=True, owned_objects=41), LOCAL_TLS, "knowit_ims_owner")
    assert identity_problems(row("knowit_ims_api", member_of=["knowit_ims_owner"]), LOCAL_TLS, "knowit_ims_api")
    assert identity_problems(row("knowit_ims_api", owns_public_schema=True), LOCAL_TLS, "knowit_ims_api")
    assert identity_problems(row("knowit_ims_api"), REMOTE_NO_TLS, "knowit_ims_api")  # remote still needs verify-full

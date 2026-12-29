"""Environment loading and database connection settings."""

import os
import pathlib

PASSWORD_VARS = {
    "migrator": "MIGRATOR_DB_PASSWORD",
    "gateway": "GATEWAY_DB_PASSWORD",
    "worker": "WORKER_DB_PASSWORD",
    "approver": "APPROVER_DB_PASSWORD",
    "admin": "ADMIN_DB_PASSWORD",
    "dashboard_ro": "DASHBOARD_DB_PASSWORD",
    "issuer": "ISSUER_DB_PASSWORD",
}


def load_env() -> None:
    """Read .env from the repo root for local runs. Real environment variables win."""
    env = pathlib.Path(__file__).parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def conninfo(role: str) -> str:
    load_env()
    return (
        f"host={os.environ.get('DB_HOST', 'localhost')} port={os.environ.get('DB_PORT', '5433')} "
        f"dbname={os.environ.get('POSTGRES_DB', 'agent_gateway')} user={role} "
        f"password={os.environ[PASSWORD_VARS[role]]}"
    )


ROOT = pathlib.Path(__file__).parent.parent


def key_file(kind: str) -> pathlib.Path:
    """Where the signing key lives. Only the issuer is given the private one."""
    load_env()
    var, default = {
        "private": ("TOKEN_PRIVATE_KEY_FILE", "keys/token-private.pem"),
        "public": ("TOKEN_PUBLIC_KEY_FILE", "keys/token-public.pem"),
    }[kind]
    path = pathlib.Path(os.environ.get(var, default))
    return path if path.is_absolute() else ROOT / path

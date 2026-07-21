"""Centralised environment configuration for service entrypoints.

Every service __main__ read the same DB and RabbitMQ env vars with the same
defaults; this is the single source so the defaults can never drift apart.
"""
import os


def db_url_from_env() -> str:
    """Postgres URL from DB_HOST/PORT/NAME/USER/PASS (platform defaults).

    build_db_url is imported lazily so this module stays dependency-free: the
    thin API gateways (user_api / management_api) import rabbit_creds_from_env
    but have no sqlalchemy, and must never transitively load orm_models.
    """
    from shared.orm_models import build_db_url
    return build_db_url(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", 5432)),
        name=os.environ.get("DB_NAME", "platform"),
        user=os.environ.get("DB_USER", "platform"),
        password=os.environ.get("DB_PASS", "platformpass"),
    )


def rabbit_creds_from_env() -> dict:
    """Kwargs for BaseService(host=, user=, password=) from RABBITMQ_HOST/USER/PASS."""
    return {
        "host": os.environ.get("RABBITMQ_HOST", "localhost"),
        "user": os.environ.get("RABBITMQ_USER", "guest"),
        "password": os.environ.get("RABBITMQ_PASS", "guest"),
    }

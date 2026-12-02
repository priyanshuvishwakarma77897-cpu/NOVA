
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import settings


def create_database_engine(
    database_url: str,
    connect_timeout_seconds: int,
):
    """Create the configured PostgreSQL engine with bounded connects."""
    return create_engine(
        database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": connect_timeout_seconds},
    )


engine = create_database_engine(
    settings.DATABASE_URL,
    settings.DATABASE_CONNECT_TIMEOUT_SECONDS,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)

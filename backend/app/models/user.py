
from sqlalchemy import Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)

    username: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        nullable=False,
    )

    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
        index=True,
    )

    password_hash: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    # Mirrors the existing single-account index created by migration
    # 7b4f792bfc78; no migration is needed for this metadata correction.
    __table_args__ = (Index("uq_users_single_account", text("(true)"), unique=True),)

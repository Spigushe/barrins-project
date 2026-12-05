"""ORM model for the `sso_handoff_codes` table — Goblin Guide SSO (ADR-21)."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SsoHandoffCode(Base):
    """A single-use, short-lived code bridging Goblin Guide to a gated app.

    Issued by `POST /sso/authorize` for one (user, application) pair and
    redeemed once by that application's gate via `POST /sso/token`. Only
    the SHA-256 of the code is stored, never the code itself. A redeemed
    row keeps `consumed_at` set rather than being deleted, so a replay is
    rejected by the same lookup; no purge job exists (ADR-21, §51).
    """

    __tablename__ = "sso_handoff_codes"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    code_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

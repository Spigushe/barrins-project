"""Add Goblin Guide SSO handoff (ADR-21)

Adds `applications.sso_redirect_uri`, the `sso_handoff_codes` table, and
registers the karn_jupyter gate's callback. Purely additive: no existing
column, row or constraint changes meaning.

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-05 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8c9d0e1f2a3"
down_revision: str | Sequence[str] | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KARN_JUPYTER_CALLBACK = "https://karn-jupyter.barrins-codex.org/_gate/callback"


def upgrade() -> None:
    """Add the SSO column + table and register karn_jupyter's callback."""
    op.add_column(
        "applications",
        sa.Column("sso_redirect_uri", sa.String(length=255), nullable=True),
    )
    op.create_table(
        "sso_handoff_codes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash"),
    )
    op.create_index(
        op.f("ix_sso_handoff_codes_user_id"),
        "sso_handoff_codes",
        ["user_id"],
        unique=False,
    )
    op.execute(
        sa.text(
            "UPDATE applications SET sso_redirect_uri = :uri WHERE key = 'karn_jupyter'"
        ).bindparams(uri=_KARN_JUPYTER_CALLBACK)
    )


def downgrade() -> None:
    """Drop the SSO table and column."""
    op.drop_index(op.f("ix_sso_handoff_codes_user_id"), table_name="sso_handoff_codes")
    op.drop_table("sso_handoff_codes")
    op.drop_column("applications", "sso_redirect_uri")

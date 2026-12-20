"""Add applications.sso_mode (ADR-21 phase 2)

`code` is today's handoff (karn_jupyter); `session` sends the user back to
the application's `url` with no code (tamiyo_scroll). Null = no SSO.
Additive: karn_jupyter keeps its behavior, and `applications.url` is not
touched — on staging identity, tamiyo_scroll's `url` is set by hand to
the staging origin (data per environment, not per migration).

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-08 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9d0e1f2a3b4"
down_revision: str | Sequence[str] | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the column, set both SSO applications' mode, then constrain it."""
    op.add_column(
        "applications",
        sa.Column("sso_mode", sa.String(length=16), nullable=True),
    )
    op.execute(
        "UPDATE applications SET sso_mode = 'code' WHERE sso_redirect_uri IS NOT NULL"
    )
    op.execute(
        "UPDATE applications SET sso_mode = 'session' "
        "WHERE key = 'tamiyo_scroll' AND sso_redirect_uri IS NULL"
    )
    op.create_check_constraint(
        "ck_applications_sso_mode_valid",
        "applications",
        "sso_mode IS NULL OR sso_mode IN ('code', 'session')",
    )
    op.create_check_constraint(
        "ck_applications_sso_mode_callback_consistent",
        "applications",
        "(sso_mode IS NOT DISTINCT FROM 'code') = (sso_redirect_uri IS NOT NULL)",
    )


def downgrade() -> None:
    """Drop the constraints and the column (handoff eligibility reverts to
    `sso_redirect_uri` alone, which the code-mode rows still carry)."""
    op.drop_constraint(
        "ck_applications_sso_mode_callback_consistent", "applications", type_="check"
    )
    op.drop_constraint("ck_applications_sso_mode_valid", "applications", type_="check")
    op.drop_column("applications", "sso_mode")

"""Store the provider's raw status in call_events; calls keeps the five lifecycle statuses.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14 18:32:00.898757

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TABLE call_events ALTER COLUMN status TYPE text")
    op.execute(
        """
        ALTER TABLE call_events ADD CONSTRAINT call_events_status_length
            CHECK (char_length(status) BETWEEN 1 AND 64)
        """
    )


def downgrade() -> None:
    """Downgrade schema. Fails if the log holds statuses outside the five, on purpose."""
    op.execute("ALTER TABLE call_events DROP CONSTRAINT call_events_status_length")
    op.execute("ALTER TABLE call_events ALTER COLUMN status TYPE call_status")

"""Empty baseline. Proves the migration pipeline works; tables arrive in later design docs.

Revision ID: 0001
Revises:
Create Date: 2026-12-14 12:26:15.216125

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass

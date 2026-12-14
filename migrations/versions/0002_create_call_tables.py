"""Create call_events (append-only event log) and calls (current state per call).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14 13:20:17.667369

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# asyncpg runs one SQL statement per call, so each statement gets its own op.execute().


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE DOMAIN call_status AS text
            CONSTRAINT call_status_known
            CHECK (VALUE IN ('initiated', 'ringing', 'in-progress', 'completed', 'failed'))
        """
    )
    op.execute(
        """
        CREATE TABLE call_events (
            event_id    text        NOT NULL,
            call_id     text        NOT NULL,
            status      call_status NOT NULL,
            occurred_at timestamptz NOT NULL,
            metadata    jsonb       NOT NULL DEFAULT '{}',
            received_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT call_events_pkey PRIMARY KEY (event_id),
            CONSTRAINT call_events_event_id_length
                CHECK (char_length(event_id) BETWEEN 1 AND 255),
            CONSTRAINT call_events_call_id_length
                CHECK (char_length(call_id) BETWEEN 1 AND 255),
            CONSTRAINT call_events_metadata_is_object
                CHECK (jsonb_typeof(metadata) = 'object')
        )
        """
    )
    op.execute(
        """
        CREATE INDEX call_events_call_id_occurred_at_idx
            ON call_events (call_id, occurred_at)
        """
    )
    op.execute(
        """
        CREATE TABLE calls (
            call_id            text        NOT NULL,
            status             call_status NOT NULL,
            status_occurred_at timestamptz NOT NULL,
            status_event_id    text        NOT NULL,
            first_seen_at      timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT calls_pkey PRIMARY KEY (call_id),
            CONSTRAINT calls_status_event_fk
                FOREIGN KEY (status_event_id) REFERENCES call_events (event_id)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE calls")
    op.execute("DROP TABLE call_events")
    op.execute("DROP DOMAIN call_status")

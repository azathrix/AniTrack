"""Server-ordered player sessions prevent stale tabs from replacing progress."""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.create_table("playback_sessions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("context", sa.String(), nullable=False),
        sa.Column("media_key", sa.String(), nullable=False),
        sa.Column("client_session", sa.String(), nullable=False),
        sa.Column("closed", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("context", "client_session"),
        sqlite_autoincrement=True)
    op.create_index("ix_playback_sessions_context", "playback_sessions", ["context"])


def downgrade():
    op.drop_table("playback_sessions")

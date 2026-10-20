"""Persistent playback progress and task-list indexes."""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table("watch_progress",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("context", sa.String(), nullable=False),
        sa.Column("media_key", sa.String(), nullable=False),
        sa.Column("position", sa.Float(), nullable=False),
        sa.Column("duration", sa.Float(), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False),
        sa.Column("selection", sa.JSON(), nullable=False),
        sa.Column("client_session", sa.String(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False))
    op.create_index("ix_watch_progress_context", "watch_progress", ["context"])
    op.create_index("ix_watch_progress_updated_at", "watch_progress", ["updated_at"])
    op.create_index("ix_jobs_retention", "jobs", ["kind", "state", "updated_at"])
    op.create_index("ix_download_tasks_list", "download_tasks", ["cleaned_at", "state", "work_id"])


def downgrade():
    op.drop_index("ix_download_tasks_list", "download_tasks")
    op.drop_index("ix_jobs_retention", "jobs")
    op.drop_table("watch_progress")

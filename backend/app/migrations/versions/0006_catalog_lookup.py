"""Index episode occupancy checks used by paged catalogue statistics."""
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.create_index("ix_download_tasks_episode_lookup", "download_tasks", ["work_id", "season", "episode", "state"])


def downgrade():
    op.drop_index("ix_download_tasks_episode_lookup", "download_tasks")

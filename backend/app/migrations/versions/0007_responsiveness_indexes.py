"""Cover media occupancy and queued-job lookups without scanning history."""
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade():
    op.create_index("ix_media_files_episode_lookup", "media_files",
                    ["work_id", "season", "episode", "episode_end", "state"])
    op.create_index("ix_jobs_state_kind_created", "jobs", ["state", "kind", "created_at", "id"])


def downgrade():
    op.drop_index("ix_jobs_state_kind_created", "jobs")
    op.drop_index("ix_media_files_episode_lookup", "media_files")

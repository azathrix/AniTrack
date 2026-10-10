"""Track aggregate feed membership and outcomes without changing legacy subscriptions."""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table("feed_entries",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("feed_id", sa.String(64), sa.ForeignKey("feeds.id"), nullable=False),
        sa.Column("resource_id", sa.String(64), sa.ForeignKey("resources.id"), nullable=False),
        sa.Column("state", sa.String(), nullable=False), sa.Column("error", sa.String(), nullable=False),
        sa.Column("work_id", sa.String(64), sa.ForeignKey("works.id")),
        sa.Column("season", sa.Integer()), sa.Column("episode", sa.Integer()),
        sa.Column("task_id", sa.String(64), sa.ForeignKey("download_tasks.id")),
        sa.UniqueConstraint("feed_id", "resource_id"))


def downgrade():
    op.drop_table("feed_entries")

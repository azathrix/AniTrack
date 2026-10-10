"""Separate website tracking and persist safe download handoffs."""
import json

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.add_column("episodes", sa.Column("source_info", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("download_tasks", sa.Column("cleaned_at", sa.String(), nullable=True))
    with op.batch_alter_table("subscriptions") as batch:
        batch.alter_column("downloader_id", existing_type=sa.String(), nullable=True)
        batch.add_column(sa.Column("kind", sa.String(), nullable=False, server_default="rss"))
        batch.add_column(sa.Column("binding", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("baseline", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("schedule_kind", sa.String(), nullable=False, server_default="interval"))
        batch.add_column(sa.Column("timezone", sa.String(), nullable=False, server_default="Asia/Hong_Kong"))
        batch.add_column(sa.Column("next_check", sa.String(), nullable=True))
    connection = op.get_bind()
    for row in connection.execute(sa.text("SELECT id, filters FROM subscriptions")).mappings():
        filters = json.loads(row["filters"] or "{}")
        if filters.get("kazumi"):
            binding = filters.pop("kazumi")
            connection.execute(sa.text("UPDATE subscriptions SET kind='kazumi', binding=:binding, filters=:filters, downloader_id=NULL WHERE id=:id"),
                {"id": row["id"], "binding": json.dumps(binding), "filters": json.dumps(filters)})
    op.create_table("torrent_previews",
        sa.Column("id", sa.String(64), primary_key=True), sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("uri", sa.Text(), nullable=False), sa.Column("name", sa.String(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False), sa.Column("expires_at", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(64), sa.ForeignKey("download_tasks.id"), nullable=True))


def downgrade():
    raise RuntimeError("Restore the pre-migration backup to downgrade without losing tracking history")

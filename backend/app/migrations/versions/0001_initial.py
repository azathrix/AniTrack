"""Create the initial schema using a frozen metadata snapshot."""
from alembic import op
from app.migrations.schema_v1 import Base

revision = "0001"
down_revision = None


def upgrade():
    Base.metadata.create_all(op.get_bind())


def downgrade():
    Base.metadata.drop_all(op.get_bind())

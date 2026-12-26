"""Keep each collection's shape history in its own append-only table."""

from alembic import op

from evermatter.collection_store.schema import SHAPE_HISTORY_SCHEMA_VERSION, _migrate_to_26

revision = str(SHAPE_HISTORY_SCHEMA_VERSION)
down_revision = str(SHAPE_HISTORY_SCHEMA_VERSION - 1)
branch_labels = None
depends_on = None


def upgrade() -> None:
    _migrate_to_26(op.get_bind().connection.driver_connection)

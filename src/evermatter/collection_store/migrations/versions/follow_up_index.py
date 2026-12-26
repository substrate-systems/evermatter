"""Add each plan row's commitment, owner and deferral to the dated-row index, and warm every plan."""

from alembic import op

from evermatter.collection_store.schema import (
    FOLLOW_UP_INDEX_SCHEMA_VERSION,
    _add_follow_up_columns,
)

# The number lives in the schema module, so a migration that merges before this one moves it there alone.
revision = str(FOLLOW_UP_INDEX_SCHEMA_VERSION)
down_revision = str(FOLLOW_UP_INDEX_SCHEMA_VERSION - 1)
branch_labels = None
depends_on = None


def upgrade() -> None:
    _add_follow_up_columns(op.get_bind().connection.driver_connection)

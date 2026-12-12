"""Add the dated-row index that the recall agenda reads, and seed its build state."""

from alembic import op

from evermatter.collection_store.schema import DATE_INDEX_SCHEMA_VERSION, _add_item_dates

# The number lives in the schema module, so a migration that merges before this one moves it there alone.
revision = str(DATE_INDEX_SCHEMA_VERSION)
down_revision = str(DATE_INDEX_SCHEMA_VERSION - 1)
branch_labels = None
depends_on = None


def upgrade() -> None:
    _add_item_dates(op.get_bind().connection.driver_connection)

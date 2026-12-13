"""Record the id that each page waiting for derivation claims, so a read by id stays indexed."""

from alembic import op

from evermatter.collection_store.schema import ID_CLAIMS_SCHEMA_VERSION, _add_id_claims

# The number lives in the schema module, so a migration that merges before this one moves it there alone.
revision = str(ID_CLAIMS_SCHEMA_VERSION)
down_revision = str(ID_CLAIMS_SCHEMA_VERSION - 1)
branch_labels = None
depends_on = None


def upgrade() -> None:
    _add_id_claims(op.get_bind().connection.driver_connection)

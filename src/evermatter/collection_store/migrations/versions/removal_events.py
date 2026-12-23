"""Mark the store as one whose history can hold a removal event.

The step changes no table and no trigger. Its number alone makes every program that cannot check a removal
event refuse the store, before the first release that can make one ships.
"""

from evermatter.collection_store.schema import REMOVAL_EVENTS_SCHEMA_VERSION

# The number lives in the schema module, so a migration that merges before this one moves it there alone.
revision = str(REMOVAL_EVENTS_SCHEMA_VERSION)
down_revision = str(REMOVAL_EVENTS_SCHEMA_VERSION - 1)
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Change nothing: the revision is the whole step."""

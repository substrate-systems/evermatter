"""The tool operation that imports a store-mode vault's file collections into its collection store.

A module of its own, so that the CLI fence (``vault_store.cli_fence``) names the operation without loading the
store; ``served_import`` runs it.
"""

OPERATION = "maintenance.collections"

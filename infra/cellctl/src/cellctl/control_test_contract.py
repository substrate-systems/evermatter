"""Shared SQL setup for disposable controller and infrastructure checks."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def _committed_sql(fixtures: Path, key: str) -> str:
    """One file of the pinned Substrate contract, read from its committed blob.

    A key may name one path or a list of paths; a list reads in order and joins the files.
    """
    contract = json.loads((fixtures / "substrate-contract.json").read_text(encoding="utf-8"))
    checkout = os.environ["CELLCTL_SUBSTRATE_CONTRACT_ROOT"]
    revision = contract.get("artifact_refs", {}).get(key, contract["ref"])
    paths = contract[key] if isinstance(contract[key], list) else [contract[key]]
    # Committed blobs keep dirty or newer checkout files outside the fixture contract.
    return "\n".join(
        subprocess.run(
            ["git", "-C", checkout, "show", f"{revision}:{path}"], check=True, capture_output=True, text=True,
        ).stdout
        for path in paths
    )


def control_test_sql(fixtures: Path) -> tuple[str, str]:
    """Load the baseline and pinned companion migration/grants without fetching."""
    schema = (fixtures / "exomem_cloud_schema.sql").read_text(encoding="utf-8")
    # Earlier migrations own entitlements; the companion migration extends this minimal stand-in.
    schema += "\nCREATE TABLE exomem_entitlements (tenant_id uuid PRIMARY KEY);\n"
    return schema + _committed_sql(fixtures, "migration"), _committed_sql(fixtures, "grants")


def import_test_sql(fixtures: Path) -> str:
    """C5's import tables, run after `control_test_sql`'s schema and before its grants."""
    return "\n".join(
        [
            "CREATE EXTENSION IF NOT EXISTS pgcrypto;",
            # C5's canonical migration also seeds the CLI client. Earlier OAuth migrations own this table.
            "CREATE TABLE exomem_oauth_clients (client_id text PRIMARY KEY, admission_mode text, enabled boolean, "
            "redirect_uris jsonb, redirect_uris_digest bytea);",
            (fixtures / "exomem_cloud_imports.sql").read_text(encoding="utf-8"),
            (fixtures / "exomem_cloud_import_cleanup.sql").read_text(encoding="utf-8"),
            _committed_sql(fixtures, "imports_migration"),
        ]
    )


def export_test_sql(fixtures: Path) -> str:
    """C6's export table, disk-use columns and export hold, run after `import_test_sql` and before the grants.

    The fixture is the Evermatter half of the pinned Substrate migration 0066. Its other half alters
    OAuth tables this disposable database only stubs, so the fixture must stay a prefix of it.
    """
    local = (fixtures / "exomem_cloud_exports.sql").read_text(encoding="utf-8")
    if not _committed_sql(fixtures, "exports_migration").startswith(local):
        raise RuntimeError("exomem_cloud_exports.sql is not the Evermatter half of the pinned migration 0066")
    return local + "\n" + _committed_sql(fixtures, "custody_migration")


def media_key_test_sql(fixtures: Path) -> str:
    """The media key columns and cellctl's grant on them, run after the pinned grants.

    The pin carries canonical migration 0081 and its guarded grants stanza. This mirror stays because the
    disposable contract still builds the columns from a fixture instead of reading 0081 as a pinned artifact;
    the final grants application makes the mirror's grant stanza redundant.
    """
    return (fixtures / "exomem_cloud_media_keys.sql").read_text(encoding="utf-8")


def media_usage_test_sql(fixtures: Path) -> str:
    """The media usage columns and cellctl's grant on them, run after the pinned grants.

    The pin carries canonical migration 0096 and its guarded grants stanza. This mirror stays because the
    disposable contract still builds the columns from a fixture instead of reading 0096 as a pinned artifact;
    its column checks express the canonical bounds in a different shape, and the final grants application
    makes the mirror's grant stanza redundant.
    """
    return (fixtures / "exomem_cloud_media_usage.sql").read_text(encoding="utf-8")


def operation_grant_test_sql(fixtures: Path) -> str:
    """The grant columns of an export and an import, and Substrate's grants on them, run after the pinned grants.

    The pin carries canonical migration 0082 and its guarded grants stanzas. This mirror stays because the
    disposable contract still builds the columns from a fixture instead of reading 0082 as a pinned artifact;
    the final grants application makes the mirror's grant stanzas redundant.
    """
    return (fixtures / "exomem_cloud_operation_grants.sql").read_text(encoding="utf-8")


def deletion_grant_test_sql(fixtures: Path) -> str:
    """Substrate's deletion grant column (automate-cell-storage-deletion D1), run after the pinned grants.

    The pin carries canonical migration 0084. This mirror is only its `deletion_grant` column: it omits
    `deletion_stopped_at`, the live-cell constraint and the finality and stop-time triggers. It stays because the
    disposable contract still builds the column from a fixture instead of reading 0084 as a pinned artifact; the
    final grants application grants Substrate's write on the column.
    """
    return (fixtures / "exomem_cloud_deletion_grants.sql").read_text(encoding="utf-8")


def key_expiry_test_sql(fixtures: Path) -> str:
    """The key-expiry evidence columns and cellctl's grant on them, run after the pinned grants.

    Substrate migration 0100 comes from its own commit. The first grants application runs before these columns
    exist in this fixture order, so its guarded 0100 stanza skips them and this mirror grants them immediately;
    the final grants application repeats the pinned stanza and makes the mirror redundant.
    """
    return (_committed_sql(fixtures, "key_expiry_migration") + "\n"
            + (fixtures / "exomem_cloud_key_expiry_grants.sql").read_text(encoding="utf-8"))


def access_record_test_sql(fixtures: Path) -> str:
    """The canonical access migration and additive grants, after the existing grant fixtures."""
    return _committed_sql(fixtures, "access_migration") + "\n" + _committed_sql(fixtures, "access_grants")


def executor_test_sql(fixtures: Path) -> str:
    """The protected executor's migrations 0102 to 0105 and Substrate's grants script, run after every other fixture.

    The grants script is idempotent and converges every role's grants to Substrate's own state, so it runs last:
    it revokes the earlier grants on the cell table and regrants them, including the executor's.
    """
    return _committed_sql(fixtures, "executor_migrations") + "\n" + _committed_sql(fixtures, "executor_grants")


def control_database_sql(fixtures: Path) -> list[str]:
    """Every script that builds a disposable control database, in the order they must run.

    Each caller that builds one runs this list, so a new fixture reaches every caller at once.
    The later fixtures follow the pinned grants, which revoke earlier grants on the cell table.
    """
    schema_sql, grants_sql = control_test_sql(fixtures)
    return [
        schema_sql,
        import_test_sql(fixtures),
        export_test_sql(fixtures),
        grants_sql,
        media_key_test_sql(fixtures),
        operation_grant_test_sql(fixtures),
        access_record_test_sql(fixtures),
        deletion_grant_test_sql(fixtures),
        media_usage_test_sql(fixtures),
        key_expiry_test_sql(fixtures),
        executor_test_sql(fixtures),
    ]

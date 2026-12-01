"""Object-storage (B2) and volume-listing (Hetzner) interfaces for cellctl.

cellctl's own code talks to the object store only through the Protocols in
`keycustodian.storage.interface`, which the key custodian package defines;
backup and restore data transfer itself is done by `restic` inside a Job pod,
not by cellctl.
"""

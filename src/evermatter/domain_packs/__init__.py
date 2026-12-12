"""Domain packs: a bundle of collection manifests, workflow skills and vocabulary entries that a vault installs as ordinary content.

A domain pack differs from a guidance pack (``evermatter.packs``): it carries parts that the user owns after install. The
modules here hold only generic machinery and name no domain.
"""

# The audit and attention review family for parts waiting for a decision.
HOLD_REVIEW_CATEGORY = "pack_part_held"
HOLD_REVIEW_NAMESPACE = "review/pack/"

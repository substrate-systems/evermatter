"""The vault suite: does a vault's own structure help an agent answer questions that need several notes or rows?

Each case is one question about a frozen personal vault, keyed with the facts a full answer states. One
headless agent session answers it through the Evermatter MCP surface, served from a working copy of that
vault. A blind judge grades the answer fact by fact. Arms differ only by data (``arms.json``): which frozen
inputs they serve and which product switches they set. See the suite's section in ``README.md``.
"""

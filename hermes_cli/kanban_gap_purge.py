"""Capability-gap destructive board removal is UNIMPLEMENTED and fail-closed.

Native init/tick locks do not exclude all writers/reopens across filesystem
removal. This is NOT installed as a global deletion/retention policy. Ordinary
native remove_board semantics remain unchanged; the effectful gap workflow must
stay disabled until its runtime owner supplies that boundary.
"""
from hermes_cli.kanban_gap_quarantine import GapRetentionConflict


def assert_board_deletable(path):
    """Never authorize gap-mediated filesystem purge from a read preflight."""
    raise GapRetentionConflict("board-purge-protection-unimplemented", action="purge-board")

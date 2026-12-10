"""Alternate module name for the placement bulletin domain (布点公报台账).

The canonical implementation is :mod:`service.domain.bulletin`; this shim
re-exports the same schema setup and handlers for callers that think of the
feature as a placement roster.
"""
from .bulletin import (  # noqa: F401
    build_snapshot,
    claim,
    compose_batch,
    fold_claims,
    issue,
    list_reports,
    open_batch,
    read,
    roll_summary,
    setup,
    stage_roll,
    withdraw_term,
)

stage_roster = stage_roll
publish_roster = issue
read_roster = read
claim_roster = claim

"""Compatibility module name for the placement bulletin feature.

The implementation lives in :mod:`service.domain.bulletin`; this module
re-exports its handlers so callers/tests importing ``service.domain.placement``
reach the same transactional functions and schema setup.
"""
from .bulletin import (  # noqa: F401
    DEFAULT_PROTECTED_RULE,
    build_policy,
    build_public_bulletin,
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

stage_placement = stage_roll
publish_bulletin = issue
read_bulletin = read
claim_bulletin = claim
list_bulletins = list_reports
compose_bulletin_batch = compose_batch

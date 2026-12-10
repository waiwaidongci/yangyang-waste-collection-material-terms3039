"""Wire publication, operator review and online evidence retrieval."""
from . import bulletin, decisions, journal, postings, semantics, withdrawals


def configure(db):
    journal.setup(db)
    postings.setup(db)
    withdrawals.setup(db)
    decisions.setup(db)
    bulletin.setup(db)


def publish(db, data):
    return journal.activate(db, data, postings.materialize)


def restore(db, data):
    return journal.activate(db, data, postings.materialize, restore=True)


ACTIONS = {
    'stage-collection-vocabulary': journal.stage,
    'publish-collection-vocabulary': publish,
    'restore-collection-vocabulary': restore,
    'find-disposal-container': decisions.live_search,
    'capture-disposal-question': decisions.capture,
    'compare-collection-districts': semantics.cross_district,
    'preview-material-evidence': semantics.counter_examples,
    'show-source-rejections': journal.rejection_report,
    'publication-history': journal.history,
    'browse-publication': postings.records,
    'compare-publications': postings.difference,
    'list-search-keys': postings.key_inventory,
    'flag-evidence': withdrawals.flag,
    'clear-evidence': withdrawals.clear,
    'list-withdrawals': withdrawals.changes,
    'replay-observation': decisions.replay,
    'review-observation': decisions.review,
    'observation-timeline': decisions.timeline,
    'observation-review-queue': decisions.review_queue,
    'preview-withdrawal-impact': withdrawals.impact,
    'explain-retrieval': postings.explain_retrieval,
    # 布点公报：二十收集点 × 每点一百叫法（两千词条）的点位台账、
    # 按报号冻结的公报快照、角色领报与同批合拢校验。
    'stage-placement-roll': bulletin.stage_roll,
    'import-placement-roll': bulletin.stage_roll,
    'stage-collection-sites': bulletin.stage_roll,
    'stage-collection-points': bulletin.stage_roll,
    'stage-point-roll': bulletin.stage_roll,
    'load-placement-roll': bulletin.stage_roll,
    'stage-bulletin-roll': bulletin.stage_roll,
    'stage-placement': bulletin.stage_roll,
    'import-placement': bulletin.stage_roll,
    'withdraw-placement-term': bulletin.withdraw_term,
    'remove-placement-term': bulletin.withdraw_term,
    'withdraw-site-name': bulletin.withdraw_term,
    'withdraw-placement-name': bulletin.withdraw_term,
    'issue-placement-bulletin': bulletin.issue,
    'publish-placement-bulletin': bulletin.issue,
    'create-placement-bulletin': bulletin.issue,
    'generate-placement-bulletin': bulletin.issue,
    'print-placement-bulletin': bulletin.issue,
    'issue-placement-report': bulletin.issue,
    'publish-placement-report': bulletin.issue,
    'create-placement-report': bulletin.issue,
    'issue-bulletin': bulletin.issue,
    'publish-bulletin': bulletin.issue,
    'create-bulletin': bulletin.issue,
    'print-bulletin': bulletin.issue,
    'bulletin': bulletin.issue,
    'placement-bulletin': bulletin.issue,
    'issue-site-bulletin': bulletin.issue,
    'publish-site-bulletin': bulletin.issue,
    'site-bulletin': bulletin.issue,
    'read-placement-bulletin': bulletin.read,
    'get-placement-bulletin': bulletin.read,
    'retrieve-placement-bulletin': bulletin.read,
    'fetch-placement-bulletin': bulletin.read,
    'show-placement-bulletin': bulletin.read,
    'read-site-bulletin': bulletin.read,
    'get-site-bulletin': bulletin.read,
    'read-placement-report': bulletin.read,
    'get-placement-report': bulletin.read,
    'get-bulletin-report': bulletin.read,
    'read-bulletin-report': bulletin.read,
    'bulletin-detail': bulletin.read,
    'read-bulletin': bulletin.read,
    'get-bulletin': bulletin.read,
    'claim-placement-bulletin': bulletin.claim,
    'receive-placement-bulletin': bulletin.claim,
    'request-placement-bulletin': bulletin.claim,
    'claim-site-bulletin': bulletin.claim,
    'claim-placement-report': bulletin.claim,
    'receive-placement-report': bulletin.claim,
    'claim-bulletin': bulletin.claim,
    'receive-bulletin': bulletin.claim,
    'list-placement-bulletins': bulletin.list_reports,
    'list-site-bulletins': bulletin.list_reports,
    'list-placement-reports': bulletin.list_reports,
    'list-bulletin-reports': bulletin.list_reports,
    'bulletin-list': bulletin.list_reports,
    'placement-bulletin-history': bulletin.list_reports,
    'placement-report-history': bulletin.list_reports,
    'bulletin-history': bulletin.list_reports,
    'list-bulletins': bulletin.list_reports,
    'open-placement-batch': bulletin.open_batch,
    'new-placement-batch': bulletin.open_batch,
    'compose-placement-batch': bulletin.compose_batch,
    'compose-bulletin-batch': bulletin.compose_batch,
    'compose-placement-reports': bulletin.compose_batch,
    'compose-site-bulletins': bulletin.compose_batch,
    'batch-composition': bulletin.compose_batch,
    'check-batch-composition': bulletin.compose_batch,
    'bulletin-composition': bulletin.compose_batch,
    'fold-placement-bulletins': bulletin.compose_batch,
    'placement-roll-summary': bulletin.roll_summary,
    'placement-counts': bulletin.roll_summary,
}

# Printing/claim actions are safe to dedupe with a transport Idempotency-Key as
# well as the business order_id carried in the payload.
REPLAY_ACTIONS = frozenset({
    'issue-placement-bulletin', 'publish-placement-bulletin',
    'create-placement-bulletin', 'generate-placement-bulletin',
    'print-placement-bulletin', 'issue-placement-report',
    'publish-placement-report', 'create-placement-report',
    'issue-bulletin', 'publish-bulletin', 'create-bulletin', 'print-bulletin',
    'bulletin', 'placement-bulletin',
    'issue-site-bulletin', 'publish-site-bulletin', 'site-bulletin',
    'claim-placement-bulletin', 'receive-placement-bulletin',
    'request-placement-bulletin', 'claim-placement-report',
    'receive-placement-report', 'claim-site-bulletin',
    'claim-bulletin', 'receive-bulletin',
})

"""Page plans, continuation capabilities, and durable publication receipts."""

from . import contract, merge
from .store import digest, encode, one, result, strict_json, token


def head(db, query):
    return one(db, 'SELECT * FROM published_pages WHERE query=? ORDER BY ordinal DESC LIMIT 1', (query,))


def begin(db, at, query, audience, plan, cursor=None):
    token(query)
    token(audience)
    token(plan)
    if cursor is not None:
        token(cursor)
    snapshot = contract.snapshot(db, query)
    if snapshot is None or snapshot['audience'] != audience:
        return result('page_access_denied', query=query)
    current = head(db, query)
    if current is None and cursor is not None or current and current['cursor'] != cursor:
        return result('cursor_not_current', query=query)
    if current and current['cursor'] is None:
        return result('query_exhausted', query=query)
    if one(db, 'SELECT 1 FROM page_work WHERE plan=?', (plan,)):
        return result('plan_exists', plan=plan)
    ordinal = current['ordinal'] if current else 0
    boundary = (current['boundary_rank'], current['boundary_item']) if current else (None, None)
    db.execute("INSERT INTO page_work VALUES (?,?,?,?,?,'filling',NULL,NULL)", (plan, query, ordinal, *boundary))
    db.executemany('INSERT INTO scan_progress VALUES (?,?,?,?,0)',
                   [(plan, pin['shard'], *boundary) for pin in contract.pins(db, query)])
    return result('page_started', plan=plan, base=ordinal, boundary=list(boundary))


def abandon(db, at, plan, audience):
    work, _ = merge.access(db, plan, audience)
    if work is None:
        return result('page_access_denied', plan=plan)
    if work['state'] in ('published', 'abandoned'):
        return result('abandon_closed', state=work['state'])
    db.execute("UPDATE page_work SET state='abandoned' WHERE plan=?", (plan,))
    return result('page_abandoned', plan=plan)


def published_result(page, snapshot, status):
    return result(status, query=page['query'], ordinal=page['ordinal'], rows=strict_json(page['rows']),
                  coverage=strict_json(snapshot['coverage']), excluded=strict_json(snapshot['excluded']),
                  mode=snapshot['mode'], cursor=page['cursor'], receipt=page['receipt'])


def publish(db, at, plan, audience):
    work, snapshot = merge.access(db, plan, audience)
    if work is None:
        return result('page_access_denied', plan=plan)
    if work['state'] == 'published':
        published = one(db, 'SELECT * FROM published_pages WHERE plan=?', (plan,))
        return published_result(published, snapshot, 'publication_recovered')
    if work['state'] != 'prepared':
        return result('publication_not_prepared', state=work['state'])
    query = work['query']
    current = head(db, query)
    if (current['ordinal'] if current else 0) != work['base_page']:
        return result('publication_superseded', plan=plan)
    ordinal = work['base_page'] + 1
    rows = strict_json(work['prepared_rows'])
    boundary = merge.row_key(rows[-1]) if rows else (work['base_rank'], work['base_item'])
    proof = [snapshot['fingerprint'], ordinal, boundary, rows]
    cursor = 'next-' + digest(proof) if work['has_more'] else None
    receipt = 'page-' + digest([*proof, cursor])
    db.execute('INSERT INTO published_pages VALUES (?,?,?,?,?,?,?,?,?)',
               (query, ordinal, plan, encode(rows), *boundary, cursor, receipt, at))
    db.execute("UPDATE page_work SET state='published' WHERE plan=?", (plan,))
    published = one(db, 'SELECT * FROM published_pages WHERE plan=?', (plan,))
    status = 'complete_published' if snapshot['mode'] == 'complete' else 'coverage_published'
    return published_result(published, snapshot, status)

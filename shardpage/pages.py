"""Page plans, continuation capabilities, and durable publication receipts."""

from . import contract, merge, switch
from .store import digest, encode, one, result, strict_json, token


def head(db, query, generation):
    return one(db, '''SELECT * FROM published_pages WHERE query=? AND generation=?
                      ORDER BY ordinal DESC LIMIT 1''', (query, generation))


def begin(db, at, query, audience, plan, cursor=None):
    token(query)
    token(audience)
    token(plan)
    if cursor is not None:
        token(cursor)
    snapshot = contract.snapshot(db, query)
    if snapshot is None or snapshot['audience'] != audience:
        return result('page_access_denied', query=query)
    record = switch.switch_record(db, query)
    if record:
        generation = 1
        current = head(db, query, generation)
        if current is None:
            expected = record['cursor']
            if expected is None:
                return result('query_exhausted', query=query)
            if cursor != expected:
                return result('cursor_not_current', query=query)
            ordinal = record['kept_ordinal']
            boundary = (record['boundary_rank'], record['boundary_item'])
        else:
            if current['cursor'] != cursor:
                return result('cursor_not_current', query=query)
            if current['cursor'] is None:
                return result('query_exhausted', query=query)
            ordinal = current['ordinal']
            boundary = (current['boundary_rank'], current['boundary_item'])
    else:
        generation = 0
        current = head(db, query, 0)
        if current is None and cursor is not None or current and current['cursor'] != cursor:
            return result('cursor_not_current', query=query)
        if current and current['cursor'] is None:
            return result('query_exhausted', query=query)
        ordinal = current['ordinal'] if current else 0
        boundary = (current['boundary_rank'], current['boundary_item']) if current else (None, None)
    if one(db, 'SELECT 1 FROM page_work WHERE plan=?', (plan,)):
        return result('plan_exists', plan=plan)
    db.execute("INSERT INTO page_work VALUES (?,?,?,?,?,'filling',NULL,NULL,?)",
               (plan, query, ordinal, *boundary, generation))
    db.executemany('INSERT INTO scan_progress VALUES (?,?,?,?,0)',
                   [(plan, shard, *boundary) for shard in switch.pin_map(db, query)])
    return result('page_started', plan=plan, base=ordinal, boundary=list(boundary), generation=generation)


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
                  coverage=strict_json(page['coverage']), excluded=strict_json(page['excluded']),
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
    generation = work['generation']
    current = head(db, query, generation)
    if generation:
        base = switch.switch_record(db, query)['kept_ordinal'] if current is None else current['ordinal']
    else:
        base = 0 if current is None else current['ordinal']
    if base != work['base_page']:
        return result('publication_superseded', plan=plan)
    ordinal = work['base_page'] + 1
    rows = strict_json(work['prepared_rows'])
    boundary = merge.row_key(rows[-1]) if rows else (work['base_rank'], work['base_item'])
    record = switch.switch_record(db, query)
    if generation:
        fingerprint = record['fingerprint']
        coverage, excluded = switch.effective_coverage(db, query)
    else:
        fingerprint = snapshot['fingerprint']
        coverage, excluded = strict_json(snapshot['coverage']), strict_json(snapshot['excluded'])
    proof = [fingerprint, ordinal, boundary, rows]
    cursor = 'next-' + digest(proof) if work['has_more'] else None
    receipt = 'page-' + digest([*proof, cursor])
    db.execute('INSERT INTO published_pages VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
               (query, ordinal, plan, encode(rows), *boundary, cursor, receipt, at, generation,
                encode(coverage), encode(excluded)))
    db.execute("UPDATE page_work SET state='published' WHERE plan=?", (plan,))
    published = one(db, 'SELECT * FROM published_pages WHERE plan=?', (plan,))
    status = 'complete_published' if snapshot['mode'] == 'complete' else 'coverage_published'
    return published_result(published, snapshot, status)

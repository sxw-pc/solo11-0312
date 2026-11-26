"""Durable shard refill and heap merge over authoritative rows."""

from heapq import merge
from itertools import islice

from . import contract, inventory
from .store import all_rows, encode, integer, one, result, token


def access(db, plan, audience):
    token(plan)
    token(audience)
    work = one(db, 'SELECT * FROM page_work WHERE plan=?', (plan,))
    snapshot = contract.snapshot(db, work['query']) if work else None
    if snapshot is None or snapshot['audience'] != audience:
        return None, None
    return work, snapshot


def buffered_count(db, plan, shard):
    return one(db, 'SELECT count(*) AS n FROM page_buffer WHERE plan=? AND shard=?', (plan, shard))['n']


def fill(db, at, plan, audience, shard, batch):
    token(shard)
    integer(batch, 1, 1000)
    work, snapshot = access(db, plan, audience)
    if work is None:
        return result('page_access_denied', plan=plan)
    if work['state'] != 'filling':
        return result('refill_closed', state=work['state'])
    progress = one(db, '''SELECT p.*,q.revision FROM scan_progress p JOIN query_pins q
                        ON p.shard=q.shard WHERE p.plan=? AND p.shard=? AND q.query=?''',
                   (plan, shard, work['query']))
    if progress is None:
        return result('shard_outside_query', shard=shard)
    before = buffered_count(db, plan, shard)
    target = snapshot['limit_rows'] + 1
    if progress['exhausted'] or before >= target:
        return result('refill_satisfied', shard=shard, buffered=before, exhausted=bool(progress['exhausted']))
    if not inventory.state(db, shard)['online']:
        return result('refill_waiting', shard=shard, revision=progress['revision'], buffered=before)
    rows = inventory.read_window(db, shard, progress['revision'], snapshot['floor'], snapshot['ceiling'],
                                 (progress['after_rank'], progress['after_item']), batch + 1)
    after = (progress['after_rank'], progress['after_item'])
    accepted, shadows, consumed = 0, 0, 0
    for row in rows[:batch]:
        item, rank = row['item'], row['rank']
        after = (rank, item)
        consumed += 1
        row_owner, _ = inventory.owner(item)
        if row_owner != shard:
            shadows += 1
            continue
        db.execute('INSERT INTO page_buffer VALUES (?,?,?,?,?)', (plan, shard, item, rank, row['caption']))
        accepted += 1
        if before + accepted == target:
            break
    exhausted = len(rows) == consumed
    db.execute('''UPDATE scan_progress SET after_rank=?,after_item=?,exhausted=?
                  WHERE plan=? AND shard=?''', (*after, int(exhausted), plan, shard))
    complete = exhausted or before + accepted >= target
    return result('refill_satisfied' if complete else 'refill_more', shard=shard, revision=progress['revision'],
                  buffered=before + accepted, skipped_shadows=shadows, exhausted=exhausted)


def row_key(row):
    return row['rank'], row['item']


def prepare(db, at, plan, audience):
    work, snapshot = access(db, plan, audience)
    if work is None:
        return result('page_access_denied', plan=plan)
    if work['state'] != 'filling':
        return result('prepare_closed', state=work['state'])
    missing = []
    streams = []
    size = snapshot['limit_rows']
    for progress in all_rows(db, 'SELECT * FROM scan_progress WHERE plan=? ORDER BY shard', (plan,)):
        rows = all_rows(db, '''SELECT item,rank,caption FROM page_buffer
                              WHERE plan=? AND shard=? ORDER BY rank,item''', (plan, progress['shard']))
        if len(rows) < size + 1 and not progress['exhausted']:
            missing.append(progress['shard'])
        streams.append(rows)
    if missing:
        return result('page_incomplete', pending=missing)
    ordered = list(islice(merge(*streams, key=row_key), size + 1))
    page = ordered[:size]
    has_more = len(ordered) > size
    db.execute("UPDATE page_work SET state='prepared',prepared_rows=?,has_more=? WHERE plan=?",
               (encode(page), int(has_more), plan))
    return result('page_prepared', plan=plan, rows=page, has_more=has_more)

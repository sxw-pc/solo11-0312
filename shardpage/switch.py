"""Explicit briefing switch: re-attach recovered shards and re-adjudicate the prefix."""

from . import contract, inventory
from .store import all_rows, digest, encode, one, result, strict_json, token


def switch_record(db, query):
    return one(db, 'SELECT * FROM query_switches WHERE query=?', (query,))


def pin_map(db, query):
    table = 'switch_pins' if switch_record(db, query) else 'query_pins'
    return {row['shard']: row['revision']
            for row in all_rows(db, f'SELECT shard,revision FROM {table} WHERE query=? ORDER BY shard',
                                 (query,))}


def effective_coverage(db, query):
    """Coverage in force for refill after the switch; the opening coverage stays in the snapshot."""
    record = switch_record(db, query)
    if not record:
        snapshot = contract.snapshot(db, query)
        return strict_json(snapshot['coverage']), strict_json(snapshot['excluded'])
    roster = strict_json(one(db, 'SELECT roster FROM query_grants WHERE grant_id=?',
                             (contract.snapshot(db, query)['grant_id'],))['roster'])
    locked = [row['shard'] for row in all_rows(
        db, 'SELECT shard FROM switch_pins WHERE query=? ORDER BY shard', (query,))]
    return locked, sorted(shard for shard in roster if shard not in locked)


def authoritative_sequence(db, pins, floor, ceiling):
    rows = []
    for shard, revision in pins.items():
        for row in inventory.read_window(db, shard, revision, floor, ceiling, (None, None), 10 ** 9):
            owner, _ = inventory.owner(row['item'])
            if owner == shard:
                rows.append(dict(row))
    return sorted(rows, key=lambda row: (row['rank'], row['item']))


def same_rows(left, right):
    if len(left) != len(right):
        return False
    for old, new in zip(left, right):
        if (old['item'], old['rank'], old['caption']) != (new['item'], new['rank'], new['caption']):
            return False
    return True


def switch(db, at, query, audience):
    token(query)
    token(audience)
    snapshot = contract.snapshot(db, query)
    if snapshot is None or snapshot['audience'] != audience:
        return result('switch_access_denied', query=query)
    if switch_record(db, query):
        return result('switch_exists', query=query)
    if snapshot['mode'] != 'delimited':
        return result('switch_denied', query=query, mode=snapshot['mode'])
    roster = strict_json(one(db, 'SELECT roster FROM query_grants WHERE grant_id=?',
                             (snapshot['grant_id'],))['roster'])
    observed = {shard: inventory.state(db, shard) for shard in roster}
    unavailable = [shard for shard in roster if not observed[shard] or not observed[shard]['online']]
    # Evidence boundary: the switch re-reads the authoritative sequence online. A roster shard
    # that is offline cannot be re-adjudicated, so the switch waits until every shard is readable.
    if unavailable:
        return result('switch_waiting', query=query, unavailable=sorted(unavailable))
    pins = {shard: observed[shard]['revision'] for shard in roster}
    sequence = authoritative_sequence(db, pins, snapshot['floor'], snapshot['ceiling'])
    size = snapshot['limit_rows']
    new_pages = [sequence[index:index + size] for index in range(0, len(sequence), size)] or [[]]
    published = all_rows(db, 'SELECT * FROM published_pages WHERE query=? AND generation=0 ORDER BY ordinal',
                         (query,))
    kept = 0
    for old_page in published:
        index = old_page['ordinal'] - 1
        if index >= len(new_pages) or not same_rows(strict_json(old_page['rows']), new_pages[index]):
            break
        kept = old_page['ordinal']
    if kept:
        boundary_page = next(page for page in published if page['ordinal'] == kept)
        boundary = (boundary_page['boundary_rank'], boundary_page['boundary_item'])
    else:
        boundary = (None, None)
    has_more = kept < len(new_pages)
    proof = ['switch', query, pins, kept, boundary]
    switch_cursor = 'next-' + digest(proof) if has_more else None
    fingerprint = digest([snapshot['fingerprint'], 'switch', pins, kept, boundary, switch_cursor])
    db.execute('INSERT INTO query_switches VALUES (?,?,?,?,?,?,?)',
               (query, kept, boundary[0], boundary[1], switch_cursor, fingerprint, at))
    db.executemany('INSERT INTO switch_pins VALUES (?,?,?)',
                   [(query, shard, revision) for shard, revision in sorted(pins.items())])
    db.execute("UPDATE page_work SET state='abandoned' WHERE query=? AND state IN ('filling','prepared')",
               (query,))
    return result('switch_locked', query=query, pins=pins, kept_ordinal=kept, boundary=list(boundary),
                  cursor=switch_cursor, fingerprint=fingerprint)

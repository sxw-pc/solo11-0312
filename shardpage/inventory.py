"""Partition inventory and immutable, locally ordered shard evidence."""

from .store import InputError, all_rows, choice, digest, integer, one, result, text, token


def owner(item):
    if not isinstance(item, str) or ':' not in item:
        raise InputError('item must be owner:identity')
    shard, identity = item.split(':', 1)
    return token(shard), token(identity)


def normalize_rows(rows):
    if not isinstance(rows, list) or len(rows) > 20_000:
        raise InputError('rows must be an array of at most 20000 records')
    items = set()
    normalized = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'item', 'rank', 'caption'}:
            raise InputError('row requires item, rank and caption')
        item, rank, caption = token(row['item']), integer(row['rank']), text(row['caption'])
        owner(item)
        if item in items:
            raise InputError('a shard revision cannot repeat an item')
        items.add(item)
        normalized.append((item, rank, caption))
    return sorted(normalized)


def install(db, at, shard, revision, rows):
    token(shard)
    integer(revision, 1)
    contents = normalize_rows(rows)
    fingerprint = digest(contents)
    existing = one(db, 'SELECT * FROM shard_revisions WHERE shard=? AND revision=?', (shard, revision))
    if existing:
        return result('revision_confirmed' if existing['fingerprint'] == fingerprint else 'revision_conflict',
                      shard=shard, revision=revision)
    head = state(db, shard)
    if revision != (head['revision'] + 1 if head else 1):
        return result('revision_gap', shard=shard, revision=revision)
    db.execute('''INSERT INTO shard_heads VALUES (?,?,1)
                  ON CONFLICT(shard) DO UPDATE SET revision=excluded.revision''', (shard, revision))
    db.execute('INSERT INTO shard_revisions VALUES (?,?,?,?)', (shard, revision, fingerprint, len(contents)))
    db.executemany('INSERT INTO shard_rows VALUES (?,?,?,?,?)',
                   [(shard, revision, item, rank, caption) for item, rank, caption in contents])
    return result('revision_pinned_available', shard=shard, revision=revision, rows=len(contents))


def availability(db, at, shard, state_to):
    token(shard)
    online = int(choice(state_to, 'online', 'offline') == 'online')
    head = state(db, shard)
    if head is None:
        return result('unknown_shard', shard=shard)
    db.execute('UPDATE shard_heads SET online=? WHERE shard=?', (online, shard))
    return result('shard_online' if online else 'shard_offline', shard=shard, revision=head['revision'])


def state(db, shard):
    return one(db, 'SELECT * FROM shard_heads WHERE shard=?', (shard,))


def read_window(db, shard, revision, floor, ceiling, after, count):
    args = [shard, revision, floor, ceiling]
    boundary = ''
    if after[0] is not None:
        boundary = 'AND (rank,item) > (?,?)'
        args.extend(after)
    args.append(count)
    return all_rows(db, f'''SELECT item, rank, caption FROM shard_rows
                            WHERE shard=? AND revision=? AND rank BETWEEN ? AND ? {boundary}
                            ORDER BY rank,item LIMIT ?''', args)

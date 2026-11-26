"""Authorization and immutable snapshot clauses."""

from . import inventory
from .store import InputError, all_rows, choice, digest, encode, identifiers, integer, one, result, strict_json, token


AUTHORITIES = {'complete': 'catalog-registrar', 'delimited': 'coverage-editor'}


def grant(db, at, grant_id, authority, audience, mode, roster, minimum=None, required=None):
    token(grant_id)
    token(authority)
    token(audience)
    mode = choice(mode, 'complete', 'delimited')
    roster = identifiers(roster)
    if len(roster) > 32:
        raise InputError('roster is limited to 32 shards')
    if authority != AUTHORITIES[mode]:
        return result('authority_denied', mode=mode)
    if mode == 'complete':
        if minimum is not None or required is not None:
            raise InputError('complete grants always require the full roster')
        minimum, required = len(roster), roster
    else:
        minimum = integer(minimum, 1, len(roster))
        required = identifiers(required, empty=True)
        if not set(required) <= set(roster) or len(required) > minimum:
            raise InputError('required shards must be a subset no larger than minimum coverage')
    if one(db, 'SELECT 1 FROM query_grants WHERE grant_id=?', (grant_id,)):
        return result('grant_exists', grant_id=grant_id)
    db.execute('INSERT INTO query_grants VALUES (?,?,?,?,?,?,?)',
               (grant_id, audience, authority, mode, encode(roster), minimum, encode(required)))
    return result('query_granted', grant_id=grant_id, mode=mode, minimum=minimum, required=required)


def open_query(db, at, query, grant_id, audience, floor, ceiling, limit_rows, exclude=None):
    token(query)
    token(grant_id)
    token(audience)
    integer(floor)
    integer(ceiling, floor)
    integer(limit_rows, 1, 100)
    excluded = [] if exclude is None else identifiers(exclude, empty=True)
    grant_row = one(db, 'SELECT * FROM query_grants WHERE grant_id=?', (grant_id,))
    if not grant_row or grant_row['audience'] != audience:
        return result('query_access_denied', query=query)
    if one(db, 'SELECT 1 FROM query_snapshots WHERE query=?', (query,)):
        return result('snapshot_exists', query=query)
    roster = strict_json(grant_row['roster'])
    required = strict_json(grant_row['required'])
    if not set(excluded) <= set(roster) or set(required) & set(excluded):
        return result('coverage_denied', required=required, excluded=excluded)
    coverage = [shard for shard in roster if shard not in excluded]
    if len(coverage) < grant_row['minimum']:
        return result('coverage_denied', minimum=grant_row['minimum'], coverage=coverage)
    observed = {shard: inventory.state(db, shard) for shard in roster}
    inexplicable = [shard for shard in excluded if observed[shard] and observed[shard]['online']]
    if inexplicable:
        return result('exclusion_requires_outage', shards=inexplicable)
    unavailable = [shard for shard in coverage if not observed[shard] or not observed[shard]['online']]
    if unavailable:
        return result('snapshot_blocked', unavailable=unavailable)
    pins = {shard: observed[shard]['revision'] for shard in coverage}
    fingerprint = digest([query, grant_id, audience, grant_row['mode'], roster, pins, excluded,
                          floor, ceiling, limit_rows])
    db.execute('INSERT INTO query_snapshots VALUES (?,?,?,?,?,?,?,?,?)',
               (query, grant_id, floor, ceiling, limit_rows, encode(coverage), encode(excluded), fingerprint, at))
    db.executemany('INSERT INTO query_pins VALUES (?,?,?)',
                   [(query, shard, revision) for shard, revision in pins.items()])
    return result('snapshot_open', query=query, mode=grant_row['mode'], pins=pins,
                  coverage=coverage, excluded=excluded, fingerprint=fingerprint)


def snapshot(db, query):
    return one(db, '''SELECT s.*,g.audience,g.mode FROM query_snapshots s
                      JOIN query_grants g USING(grant_id) WHERE query=?''', (query,))


def pins(db, query):
    return all_rows(db, 'SELECT shard,revision FROM query_pins WHERE query=? ORDER BY shard', (query,))

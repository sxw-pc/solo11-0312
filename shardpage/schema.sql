CREATE TABLE IF NOT EXISTS shard_heads (
    shard TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    online INTEGER NOT NULL CHECK(online IN (0,1))
);
CREATE TABLE IF NOT EXISTS shard_revisions (
    shard TEXT NOT NULL REFERENCES shard_heads(shard),
    revision INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    PRIMARY KEY (shard, revision)
);
CREATE TABLE IF NOT EXISTS shard_rows (
    shard TEXT NOT NULL,
    revision INTEGER NOT NULL,
    item TEXT NOT NULL,
    rank INTEGER NOT NULL,
    caption TEXT NOT NULL,
    PRIMARY KEY (shard, revision, item),
    FOREIGN KEY (shard, revision) REFERENCES shard_revisions(shard, revision)
);
CREATE INDEX IF NOT EXISTS shard_rank ON shard_rows(shard, revision, rank, item);

CREATE TABLE IF NOT EXISTS query_grants (
    grant_id TEXT PRIMARY KEY,
    audience TEXT NOT NULL,
    authority TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('complete','delimited')),
    roster TEXT NOT NULL,
    minimum INTEGER NOT NULL,
    required TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS query_snapshots (
    query TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES query_grants(grant_id),
    floor INTEGER NOT NULL,
    ceiling INTEGER NOT NULL,
    limit_rows INTEGER NOT NULL,
    coverage TEXT NOT NULL,
    excluded TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    opened_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS query_pins (
    query TEXT NOT NULL REFERENCES query_snapshots(query),
    shard TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY(query, shard),
    FOREIGN KEY(shard,revision) REFERENCES shard_revisions(shard, revision)
);
CREATE TABLE IF NOT EXISTS query_switches (
    query TEXT PRIMARY KEY REFERENCES query_snapshots(query),
    kept_ordinal INTEGER NOT NULL,
    boundary_rank INTEGER,
    boundary_item TEXT,
    cursor TEXT UNIQUE,
    fingerprint TEXT NOT NULL,
    switched_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS switch_pins (
    query TEXT NOT NULL REFERENCES query_switches(query),
    shard TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY(query, shard),
    FOREIGN KEY(shard,revision) REFERENCES shard_revisions(shard, revision)
);

CREATE TABLE IF NOT EXISTS page_work (
    plan TEXT PRIMARY KEY,
    query TEXT NOT NULL REFERENCES query_snapshots(query),
    base_page INTEGER NOT NULL,
    base_rank INTEGER,
    base_item TEXT,
    state TEXT NOT NULL CHECK(state IN ('filling','prepared','published','abandoned')),
    prepared_rows TEXT,
    has_more INTEGER CHECK(has_more IN (0,1)),
    generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS scan_progress (
    plan TEXT NOT NULL REFERENCES page_work(plan),
    shard TEXT NOT NULL,
    after_rank INTEGER,
    after_item TEXT,
    exhausted INTEGER NOT NULL CHECK(exhausted IN (0,1)),
    PRIMARY KEY(plan,shard)
);
CREATE TABLE IF NOT EXISTS page_buffer (
    plan TEXT NOT NULL,
    shard TEXT NOT NULL,
    item TEXT NOT NULL,
    rank INTEGER NOT NULL,
    caption TEXT NOT NULL,
    PRIMARY KEY(plan, shard, item),
    FOREIGN KEY(plan,shard) REFERENCES scan_progress(plan,shard)
);
CREATE TABLE IF NOT EXISTS published_pages (
    query TEXT NOT NULL REFERENCES query_snapshots(query),
    ordinal INTEGER NOT NULL,
    plan TEXT NOT NULL UNIQUE REFERENCES page_work(plan),
    rows TEXT NOT NULL,
    boundary_rank INTEGER,
    boundary_item TEXT,
    cursor TEXT UNIQUE,
    receipt TEXT NOT NULL UNIQUE,
    published_at INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    coverage TEXT NOT NULL DEFAULT '[]',
    excluded TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY(query,ordinal,generation)
);

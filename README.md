# 分片查询全局续页裁定台

An offline catalog pagination workbench. A registry publisher requires complete results from all shards. A briefing desk may publish a different, explicitly coverage-delimited result under its own grant. A missing shard can block one publisher while the other legally publishes a narrower result from the same inventory. The demo uses a synthetic artifact catalog.

## Run from the checkout

Python 3.10+ with its standard library and SQLite. The checkout is directly importable, with no dependency installation, network, or external database.

```text
python -B -m shardpage --help
python -B -m shardpage --db catalog.sqlite demo
python -B -m shardpage --db catalog.sqlite snapshot published_pages
python -B -m shardpage --db catalog.sqlite audit
python -B -m unittest discover -s tests -t . -v
```

`demo` and `replay` require new database paths. Operations take an explicit observation clock and an idempotency key. PowerShell users can pass a UTF-8 JSON file through `--file` to avoid quote escaping for inline objects. `snapshot` reads materialized tables without changing the database. Domain decisions, including refusals, are returned as JSON and committed. Malformed commands return `input_error` with exit 2 and roll back. An exact retry with the same identifier returns the original outcome with `duplicate: true`. Reusing the identifier with different inputs fails.

## Shard inventory

| Operation | Fields | Decision |
|---|---|---|
| `inventory install` | `shard`, `revision`, `rows` | Seal successive immutable revisions, confirm identical canonical contents, or reject a gap/conflict. |
| `inventory availability` | `shard`, `state_to` | Make existing revisions readable or unavailable without changing the current head or pinned contents. |

Rows have `item` (`owner:identity`), integer `rank`, and nonempty `caption`. A shard can retain physical shadows for other owners. Only the owner's physical copy becomes a candidate, even when the shadow has a better rank or the owner lies outside an authorized subset. Multiple copies of one identity inside a single shard revision are invalid. An empty sealed shard is valid and distinct from a missing shard. Shell retries and out-of-service revision intake do not change snapshot pins.

## Snapshot contracts

| Operation | Fields | Decision |
|---|---|---|
| `query grant` | `grant_id`, `authority`, `audience`, `mode`, `roster`; delimited additionally takes `minimum` and `required` | Issue an audience-bound grant. `catalog-registrar` issues `complete`; `coverage-editor` issues `delimited`. |
| `query open` | `query`, `grant_id`, `audience`, `floor`, `ceiling`, `limit_rows`, optional `exclude` | Bind coverage, revision pins, inclusive rank range, size, and audience. Block absent included shards. |

A delimited opening names absent optional shards. Coverage must meet its minimum and include all mandatory shards. A healthy shard cannot be excluded through this command. A late recovery cannot expand an open snapshot. Complete contracts fix coverage to their entire roster. The mode, covered shards, omitted shards, and pins are persisted. Identities and grants are simulator inputs; command access uses the audience assigned to the grant.

## Briefing switch after shard recovery

| Operation | Fields | Decision |
|---|---|---|
| `query switch` | `query`, `audience` | Re-attach every roster shard, lock the current head revision of each, re-adjudicate the published prefix, and reissue the continuation cursor. |

A delimited briefing whose excluded shard has recovered can be switched exactly once by its original audience; complete contracts and other readers are refused. The switch locks the current head revision of **every** shard on the grant roster at that instant. Later sealed revisions, including an empty revision that becomes a shard head, never enter refill for this query: subsequent `page fill` always reads the locked revisions.

The prefix ruling compares each old published page, in its original order, against the global authoritative sequence rebuilt from the locked revisions and re-chunked at the same page size. A page is kept only when its row count, row order, and every row's item, rank, and caption all match; the first differing page ends the retained prefix. Shadow rows never become candidates. Three effects commit together: the prefix ruling, a replacement cursor issued from the retained boundary (distinct from every old cursor), and the loss of publication eligibility for every unpublished plan of the old generation. If no page can be kept, replacement restarts at page 1; if the retained prefix already exhausts the new sequence, no cursor is issued and the query is closed. Even if an active ordinal returns to an old base ordinal, an old plan never regains eligibility.

Already published pages keep their original receipts. A later `page publish` against an old published plan still recovers its original rows, coverage, and receipt, but the recovered old cursor cannot advance the switched query: only the replacement cursor opens new work, which carries generation 1 and the full roster coverage. Refused switch attempts (`switch_waiting`, `switch_denied`, access failures) change no business state and are journaled like any other domain decision.

**Evidence boundary.** The prefix ruling re-reads each roster shard online at its current head. If any roster shard is unavailable, the switch returns `switch_waiting` naming the shards; prepared old plans remain publishable on their original pins while waiting, and the switch is retried once the shard is readable. Evidence gaps or revision mismatches can only produce a wait, never a partial lock. An implementation that can reconstruct an offline shard's full authoritative sequence over the comparison interval from committed same-revision material may switch immediately instead; this build uses the conservative online-reread boundary, which both deliveries permit.

## Page refill, merge, and publication

| Operation | Fields | Decision |
|---|---|---|
| `page begin` | `plan`, `query`, `audience`, optional `cursor` | Start against the snapshot head and its exclusive `(rank,item)` boundary. |
| `page fill` | `plan`, `audience`, `shard`, `batch` | Advance at most `batch` physical positions in the pinned revision. Persist progress, eligible candidates, and true exhaustion. |
| `page prepare` | `plan`, `audience` | Require `limit_rows + 1` owner rows or exhaustion per shard, then k-way merge. Store the candidate page without exposing a continuation. |
| `page publish` | `plan`, `audience` | Atomically publish a page, receipt, and next cursor. A retry can recover the existing receipt. |
| `page abandon` | `plan`, `audience` | Close unfinished work without consuming the head. |

Lookahead is capped per shard. A batch with only shadows still advances that shard's local scan, and a physical outage before sufficient evidence suspends refill. Recovered reads use the exact pinned revision. The merge sorts by `(rank, item)` using binary item order and returns at most the fixed page size. The next page starts strictly after that tuple in every shard and rescans any lookahead beyond it. A prepared plan has sufficient evidence to publish if a shard goes offline later. If two plans are prepared against one base ordinal, exactly one can publish. Terminal pages, including an empty first page, receive a receipt and a null cursor.

`fixtures/catalog.json` contains a rank tie across owners and conflicting shadows. `fixtures/demo.json` runs the briefing and registry work together, interrupts the registry while north is offline, advances the north head, then restores service and completes the original pinned page. A second publication request recovers the materialized receipt.

## Recovery and evidence

```text
python -B -m shardpage --db catalog.sqlite export
python -B -m shardpage --db recovered.sqlite replay originals.json
python -B -m shardpage --db recovered.sqlite audit
```

Save `export` stdout as UTF-8 `originals.json`. It contains only the original operation envelopes, including refused business operations. Each transaction commits the domain writes, decision JSON, and command hash chain together. Audit opens the original read-only, independently reruns commands into a new SQLite database in memory, compares every recomputed decision and every materialized business table, and returns JSON `verified` with typed `differences`. A mismatch exits 1. The chain detects accidental edits to commands that produce the same business state. It is not a signature or outside retention service. Rebuilding a new file from known-good original inputs recovers business state without copying materialized rows or logged outcomes.

See `inventory.py` for revision intake, `contract.py` for grant and pinning, `switch.py` for roster re-locking and prefix adjudication, `merge.py` for filling and selection, and `pages.py` for continuation and publication. The workbench models one ascending rank ordering and one scope per query, with explicit availability input. It models neither shard relocation nor production credential issuance.

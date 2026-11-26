import random

from .scenario import CATALOG, ROSTER, ShardScenario, record


class PageTest(ShardScenario):
    def test_shadows_do_not_fill_lookahead_and_resume_exact_local_boundary(self):
        self.install('east', [record('west:x', 1), record('west:y', 2), record('east:a', 3),
                              record('east:b', 4), record('east:c', 5), record('east:d', 6)])
        self.install('west', [])
        self.grants(['east', 'west'])
        self.open('q', limit=2)
        self.begin('p')
        first = self.expect('refill_more', 'page.fill', plan='p', shard='east', audience=CATALOG, batch=2)
        self.assertEqual((0, 2), (first['buffered'], first['skipped_shadows']))
        self.assertEqual('west:y', next(r for r in self.table('scan_progress') if r['shard'] == 'east')['after_item'])
        self.expect('page_incomplete', 'page.prepare', plan='p', audience=CATALOG)
        self.fill('p', 'east', batch=10)
        self.fill('p', 'west')
        prepared = self.prepare('p')
        self.assertEqual(['east:a', 'east:b'], [r['item'] for r in prepared['rows']])
        self.assertTrue(prepared['has_more'])
        self.assertEqual(3, len(self.table('page_buffer')))

    def test_empty_range_publishes_terminal_receipt(self):
        self.inventory()
        self.grants()
        self.open('q', floor=60, ceiling=60)
        self.begin('empty')
        for shard in ROSTER:
            self.assertTrue(self.fill('empty', shard)['exhausted'])
        self.assertEqual([], self.prepare('empty')['rows'])
        published = self.publish('empty')
        self.assertIsNone(published['cursor'])
        self.assertTrue(published['receipt'].startswith('page-'))
        self.expect('query_exhausted', 'page.begin', query='q', plan='again', audience=CATALOG)

    def test_abandoned_preparation_cannot_publish_or_consume_query_head(self):
        self.inventory()
        self.grants()
        self.open('q')
        self.begin('old')
        for shard in ROSTER:
            self.fill('old', shard)
        self.prepare('old')
        self.expect('page_abandoned', 'page.abandon', plan='old', audience=CATALOG)
        self.expect('publication_not_prepared', 'page.publish', plan='old', audience=CATALOG)
        self.expect('refill_closed', 'page.fill', plan='old', audience=CATALOG, shard='east', batch=2)
        self.assertEqual([], self.table('published_pages'))
        self.assertEqual(0, self.begin('new')['base'])

    def test_global_bounded_merge_matches_sorted_owner_oracle_across_many_pages(self):
        rng = random.Random(607)
        owner_rows = {s: [record(f'{s}:copy-{i}', rng.randrange(16), caption=f'{s}/{i}') for i in range(15)]
                      for s in ROSTER}
        for shard in ROSTER:
            shadows = [record(row['item'], rng.randrange(8), caption='wrong')
                       for other in ROSTER if other != shard for row in owner_rows[other][:5]]
            rows = owner_rows[shard] + shadows
            rng.shuffle(rows)
            self.install(shard, rows)
        self.grants()
        self.open('q', limit=4, floor=2, ceiling=11)
        observed = []
        cursor = None
        expected = sorted((r for rows in owner_rows.values() for r in rows if 2 <= r['rank'] <= 11),
                          key=lambda r: (r['rank'], r['item']))
        for ordinal in range(1, len(expected) + 1):
            plan = f'page-{ordinal}'
            self.begin(plan, cursor=cursor)
            for shard in reversed(ROSTER):
                self.fill(plan, shard, batch=rng.randrange(1, 5))
            self.prepare(plan)
            published = self.publish(plan)
            self.assertEqual(ordinal, published['ordinal'])
            observed.extend(published['rows'])
            cursor = published['cursor']
            if cursor is None:
                break
        self.assertEqual(expected, observed)
        self.assertFalse(cursor)
        self.assertTrue(all(sum(1 for b in self.table('page_buffer') if b['plan'] == p['plan']) <= 15
                            for p in self.table('page_work')))

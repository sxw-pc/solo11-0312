from concurrent.futures import ThreadPoolExecutor

from shardpage.app import STORE

from .scenario import CATALOG, EDITOR, ROSTER, ShardScenario, record


class RecoveryTest(ShardScenario):
    def test_pinned_revision_refills_after_outage_without_moving_global_tie(self):
        self.inventory()
        self.grants()
        self.open('q', limit=4)
        self.begin('first')
        partial = self.expect('refill_more', 'page.fill', plan='first', audience=CATALOG, shard='east', batch=1)
        self.assertEqual((1, 0), (partial['skipped_shadows'], partial['buffered']))
        self.fill('first', 'west')
        self.availability('north', False)
        self.install('north', [record('north:new-head-would-sort-first', 0)], 2)
        self.assertEqual(1, self.expect('refill_waiting', 'page.fill', plan='first', audience=CATALOG,
                                       shard='north', batch=1)['revision'])
        self.assertEqual(['east', 'north'], self.expect('page_incomplete', 'page.prepare', plan='first',
                                                        audience=CATALOG)['pending'])
        self.expect('publication_not_prepared', 'page.publish', plan='first', audience=CATALOG)
        self.assertFalse(self.table('published_pages'))
        self.availability('north', True)
        self.fill('first', 'north')
        self.fill('first', 'east')
        self.prepare('first')
        first = self.publish('first')
        self.assertEqual(['north:fragment', 'west:clip', 'east:folio', 'east:glass'],
                         [row['item'] for row in first['rows']])
        start = self.begin('second', cursor=first['cursor'])
        self.assertEqual([7, 'east:glass'], start['boundary'])
        for shard in ROSTER:
            self.fill('second', shard)
        self.prepare('second')
        second = self.publish('second')
        self.assertEqual(['east:ink', 'north:glaze', 'west:marble', 'north:handle'],
                         [row['item'] for row in second['rows']])
        self.assert_replay()

    def test_independent_coverage_publication_and_complete_recovery_from_same_inventory(self):
        self.inventory()
        self.grants()
        self.availability('west', False)
        self.open('all-shards', status='snapshot_blocked')
        self.open('all-shards', exclude=['west'], status='coverage_denied')
        self.open('coverage', audience=EDITOR, exclude=['west'], limit=20)
        self.begin('public-excerpt', query='coverage', audience=EDITOR)
        self.expect('shard_outside_query', 'page.fill', plan='public-excerpt', audience=EDITOR,
                    shard='west', batch=4)
        self.fill('public-excerpt', 'east', audience=EDITOR)
        self.availability('west', True)
        self.open('all-shards', limit=20)
        self.fill('public-excerpt', 'north', audience=EDITOR)
        self.prepare('public-excerpt', EDITOR)
        subset = self.publish('public-excerpt', EDITOR)
        self.assertEqual((['east', 'north'], ['west']), (subset['coverage'], subset['excluded']))
        self.assertNotIn('west:clip', [row['item'] for row in subset['rows']])
        self.begin('register', query='all-shards')
        for shard in ROSTER:
            self.fill('register', shard)
        self.prepare('register')
        full = self.publish('register')
        self.assertEqual((ROSTER, []), (full['coverage'], full['excluded']))
        self.assertEqual(3, len(full['rows']) - len(subset['rows']))
        self.assertNotEqual(full['receipt'], subset['receipt'])
        self.assert_replay()

    def test_prepared_race_and_lost_ack_recover_same_cursor_after_restart(self):
        self.inventory()
        self.grants()
        self.open('q')
        self.open('another')
        for plan in ('a', 'b'):
            self.begin(plan)
            for shard in ROSTER:
                self.fill(plan, shard)
            self.prepare(plan)
        self.assertFalse(self.table('published_pages'))
        commands = [self.command('page.publish', at=self.tick, plan=plan, audience=CATALOG) for plan in ('a', 'b')]
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda c: STORE.execute(self.db, c), commands))
        self.assertCountEqual(['complete_published', 'publication_superseded'], [o['status'] for o in outcomes])
        winner = next(command['data']['plan'] for command, decision in zip(commands, outcomes)
                      if decision['status'] == 'complete_published')
        original = next(o for o in outcomes if o['status'] == 'complete_published')
        recovered = self.cli(self.db, 'page', 'publish', '--at', str(self.tick + 1), '--id', 'receipt-again',
                             '--data', f'{{"plan":"{winner}","audience":"catalog"}}')
        self.tick += 1
        self.assertEqual('publication_recovered', recovered['status'])
        self.assertEqual((original['receipt'], original['cursor'], original['rows']),
                         (recovered['receipt'], recovered['cursor'], recovered['rows']))
        self.expect('cursor_not_current', 'page.begin', query='another', plan='bad', audience=CATALOG,
                    cursor=recovered['cursor'])
        self.expect('cursor_not_current', 'page.begin', query='q', plan='stale', audience=CATALOG)
        self.assertEqual(1, len(self.table('published_pages')))
        self.begin('next', cursor=recovered['cursor'])
        self.assert_replay()

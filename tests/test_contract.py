from shardpage.app import STORE
from shardpage.store import InputError

from .scenario import CATALOG, EDITOR, ROSTER, ShardScenario, record


class ContractTest(ShardScenario):
    def test_revision_immutability_and_new_head_during_outage(self):
        rows = [record('east:b', 3), record('east:a', 1)]
        self.install('east', rows)
        self.expect('revision_confirmed', 'inventory.install', shard='east', revision=1, rows=rows[::-1])
        self.expect('revision_conflict', 'inventory.install', shard='east', revision=1, rows=rows[:1])
        self.expect('revision_gap', 'inventory.install', shard='east', revision=3, rows=[])
        self.availability('east', False)
        self.install('east', [], 2)
        self.assertEqual([{'online': 0, 'revision': 2, 'shard': 'east'}], self.table('shard_heads'))
        self.assertEqual(2, len(self.table('shard_rows')))
        self.assertEqual(2, self.availability('east', True)['revision'])

    def test_invalid_revision_rows_rollback_and_exact_command_retry(self):
        self.install('east', [])
        data = dict(shard='east', revision=2, rows=[record('east:a', 1), record('east:a', 2)])
        command = self.command('inventory.install', **data)
        with self.assertRaisesRegex(InputError, 'repeat'):
            STORE.execute(self.db, command)
        self.assertEqual(1, self.table('shard_heads')[0]['revision'])
        command['data']['rows'].pop()
        first = STORE.execute(self.db, command)
        self.assertEqual({**first, 'duplicate': True}, STORE.execute(self.db, command))
        command['data']['rows'][0]['rank'] = 9
        with self.assertRaisesRegex(InputError, 'different input'):
            STORE.execute(self.db, command)
        self.assertEqual(1, self.table('shard_rows')[0]['rank'])

    def test_exact_authority_and_reader_reject_cross_purpose_access(self):
        self.inventory()
        self.expect('authority_denied', 'query.grant', grant_id='pirate', authority='coverage-editor',
                    audience=EDITOR, mode='complete', roster=ROSTER)
        self.expect('authority_denied', 'query.grant', grant_id='other', authority='catalog-registrar',
                    audience=CATALOG, mode='delimited', roster=ROSTER, minimum=2, required=[])
        self.grants()
        self.expect('query_access_denied', 'query.open', query='q', grant_id='limited', audience=CATALOG,
                    floor=0, ceiling=99, limit_rows=4)
        self.open('q')
        self.expect('page_access_denied', 'page.begin', query='q', audience=EDITOR, plan='bad')
        self.assertEqual([], self.table('page_work'))

    def test_exclusions_require_minimum_mandatory_shards_and_real_outage(self):
        self.inventory()
        self.grants()
        self.open('q', audience=EDITOR, exclude=['north'], status='exclusion_requires_outage')
        self.availability('east', False)
        self.open('q', audience=EDITOR, exclude=['east'], status='coverage_denied')
        self.availability('east', True)
        self.availability('north', False)
        self.availability('west', False)
        self.open('q', audience=EDITOR, exclude=['north', 'west'], status='coverage_denied')
        self.open('q', audience=EDITOR, exclude=['west', 'moon'], status='coverage_denied')
        self.open('q', audience=EDITOR, exclude=['west'], status='snapshot_blocked')
        self.availability('north', True)
        opened = self.open('q', audience=EDITOR, exclude=['west'])
        self.assertEqual({'east': 1, 'north': 1}, opened['pins'])
        self.open('q', audience=EDITOR, exclude=['west'], status='snapshot_exists')
        self.assertEqual(2, len(self.table('query_pins')))

    def test_unknown_participant_blocks_complete_and_is_disclosed_if_authorized(self):
        self.install('east', [])
        self.install('north', [])
        self.grants()
        blocked = self.open('full', status='snapshot_blocked')
        self.assertEqual(['west'], blocked['unavailable'])
        limited = self.open('excerpt', audience=EDITOR, exclude=['west'])
        self.assertEqual(['west'], limited['excluded'])
        self.install('west', [])
        self.assertEqual({'east': 1, 'north': 1, 'west': 1}, self.open('full')['pins'])
        self.assertEqual(5, len(self.table('query_pins')))

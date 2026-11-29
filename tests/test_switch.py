"""Regression tests for the explicit briefing switch after missing-shard recovery."""

from shardpage.app import STORE
from shardpage.replay import audit, export_inputs, rebuild
from shardpage.store import encode, strict_json

from .support import WorkbenchTest


EDITOR = 'briefing'
ROSTER = ['east', 'west']


def rec(item, rank, caption=None):
    return {'item': item, 'rank': rank, 'caption': caption if caption is not None else item}


EAST_REV1 = [rec('east:a', 1), rec('east:b', 3), rec('east:c', 5, 'old'),
             rec('east:d', 7), rec('east:e', 8)]
EAST_REV2 = [rec('east:a', 1), rec('east:b', 3), rec('east:c', 5, 'revised'),
             rec('east:d', 7), rec('east:e', 8)]
WEST_REV2 = [rec('west:x', 3), rec('west:y', 9), rec('east:ghost', 0)]


class SwitchTest(WorkbenchTest):
    def grant_and_open_with_west_excluded(self):
        self.expect('revision_pinned_available', 'inventory.install', shard='east',
                    revision=1, rows=EAST_REV1)
        self.expect('revision_pinned_available', 'inventory.install', shard='west',
                    revision=1, rows=[rec('west:gone', 4)])
        self.expect('shard_offline', 'inventory.availability', shard='west', state_to='offline')
        self.expect('query_granted', 'query.grant', grant_id='g', authority='coverage-editor',
                    audience=EDITOR, mode='delimited', roster=ROSTER, minimum=1, required=['east'])
        opened = self.expect('snapshot_open', 'query.open', query='q', grant_id='g', audience=EDITOR,
                             floor=0, ceiling=99, limit_rows=2, exclude=['west'])
        self.assertEqual({'east': 1}, opened['pins'])
        self.assertEqual((['east'], ['west']), (opened['coverage'], opened['excluded']))

    def fill_plan(self, plan, shards=('east',)):
        for shard in shards:
            for _ in range(50):
                refill = self.run_op('page.fill', plan=plan, shard=shard, audience=EDITOR, batch=5)
                if refill['status'] == 'refill_satisfied':
                    break
                self.assertEqual('refill_more', refill['status'], refill)
            else:
                self.fail(f'refill never resolved: {plan}/{shard}')

    def begin(self, plan, cursor=None):
        return self.expect('page_started', 'page.begin', query='q', audience=EDITOR,
                           plan=plan, cursor=cursor)

    def prepare(self, plan):
        return self.expect('page_prepared', 'page.prepare', plan=plan, audience=EDITOR)

    def publish(self, plan):
        return self.expect('coverage_published', 'page.publish', plan=plan, audience=EDITOR)

    def build_two_published_pages_and_two_drafts(self):
        """Page 1 (a,b) published; two page-2 drafts, only p2a published; p3 (e) prepared."""
        self.begin('p1')
        self.fill_plan('p1')
        self.prepare('p1')
        page1 = self.publish('p1')
        self.assertEqual(['east:a', 'east:b'], [r['item'] for r in page1['rows']])
        self.begin('p2a', cursor=page1['cursor'])
        self.fill_plan('p2a')
        self.prepare('p2a')
        self.begin('p2b', cursor=page1['cursor'])
        self.fill_plan('p2b')
        p2b_start = self.table('page_work')
        self.prepare('p2b')
        page2 = self.publish('p2a')
        self.assertEqual(['east:c', 'east:d'], [r['item'] for r in page2['rows']])
        self.assertEqual('old', page2['rows'][0]['caption'])
        self.expect('publication_superseded', 'page.publish', plan='p2b', audience=EDITOR)
        # the losing draft is still based on page 1
        loser = next(row for row in p2b_start if row['plan'] == 'p2b')
        winner = next(row for row in self.table('page_work') if row['plan'] == 'p2a')
        self.assertEqual((1, 1), (loser['base_page'], winner['base_page']))
        self.begin('p3', cursor=page2['cursor'])
        self.fill_plan('p3')
        prepared = self.prepare('p3')
        self.assertEqual(['east:e'], [r['item'] for r in prepared['rows']])
        return page1, page2

    def recover_shards_to_revision_two(self):
        self.expect('revision_pinned_available', 'inventory.install', shard='east',
                    revision=2, rows=EAST_REV2)
        self.expect('revision_pinned_available', 'inventory.install', shard='west',
                    revision=2, rows=WEST_REV2)
        self.expect('shard_online', 'inventory.availability', shard='west', state_to='online')

    def test_scenario_1_pinned_revision_still_serves_terminal_page_after_new_heads(self):
        self.grant_and_open_with_west_excluded()
        page1, page2 = self.build_two_published_pages_and_two_drafts()
        self.recover_shards_to_revision_two()
        # the original page-2 cursor remains valid against the east revision 1 pin and finishes
        terminal = self.publish('p3')
        self.assertEqual(['east:e'], [r['item'] for r in terminal['rows']])
        self.assertIsNone(terminal['cursor'])
        self.assertEqual((['east'], ['west']), (terminal['coverage'], terminal['excluded']))
        # the opening snapshot never expanded to west even after its recovery
        self.assertEqual([('east', 1)], [(r['shard'], r['revision']) for r in self.table('query_pins')])
        self.assertEqual([], self.table('query_switches'))

    def test_switch_locks_roster_revisions_keeps_prefix_and_reissues_cursor(self):
        self.grant_and_open_with_west_excluded()
        page1, page2 = self.build_two_published_pages_and_two_drafts()
        self.recover_shards_to_revision_two()
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        self.assertEqual(1, locked['kept_ordinal'])
        self.assertEqual([3, 'east:b'], locked['boundary'])
        self.assertEqual({'east': 2, 'west': 2}, locked['pins'])
        new_cursor = locked['cursor']
        self.assertIsNotNone(new_cursor)
        self.assertNotIn(new_cursor, (page1['cursor'], page2['cursor']))
        self.expect('switch_exists', 'query.switch', query='q', audience=EDITOR)
        self.expect('switch_access_denied', 'query.switch', query='q', audience='catalog')
        # both old cursors are dead; the replacement cursor opens page 2 at the retained boundary
        self.expect('cursor_not_current', 'page.begin', query='q', audience=EDITOR,
                    plan='stale-1', cursor=page1['cursor'])
        self.expect('cursor_not_current', 'page.begin', query='q', audience=EDITOR,
                    plan='stale-2', cursor=page2['cursor'])
        started = self.begin('new-2', cursor=new_cursor)
        self.assertEqual((1, [3, 'east:b'], 1), (started['base'], started['boundary'],
                                                 started['generation']))

    def test_old_drafts_lose_eligibility_but_old_receipts_still_recover(self):
        self.grant_and_open_with_west_excluded()
        page1, page2 = self.build_two_published_pages_and_two_drafts()
        self.recover_shards_to_revision_two()
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        # both old, unpublished drafts were abandoned by the switch and cannot publish
        self.expect('publication_not_prepared', 'page.publish', plan='p2b', audience=EDITOR)
        self.expect('publication_not_prepared', 'page.publish', plan='p3', audience=EDITOR)
        # the replacement cursor can still open a page
        self.begin('new-2', cursor=locked['cursor'])
        # a fresh command id (restart) recovers the original receipt with original rows/coverage
        recovered = self.expect('publication_recovered', 'page.publish', plan='p2a', audience=EDITOR)
        self.assertEqual(page2['receipt'], recovered['receipt'])
        self.assertEqual(page2['cursor'], recovered['cursor'])
        self.assertEqual([r['item'] for r in page2['rows']], [r['item'] for r in recovered['rows']])
        self.assertEqual((['east'], ['west']), (recovered['coverage'], recovered['excluded']))
        # the recovered old cursor cannot advance the query anymore
        self.expect('cursor_not_current', 'page.begin', query='q', audience=EDITOR,
                    plan='reused-old', cursor=recovered['cursor'])

    def test_later_sealed_head_is_ignored_and_locked_revision_fills_new_pages(self):
        self.grant_and_open_with_west_excluded()
        page1, page2 = self.build_two_published_pages_and_two_drafts()
        self.recover_shards_to_revision_two()
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        # a later sealed empty head may exist, but refill stays on locked east revision 2
        self.expect('revision_pinned_available', 'inventory.install', shard='east',
                    revision=3, rows=[])
        east_head = next(h for h in self.table('shard_heads') if h['shard'] == 'east')
        self.assertEqual(3, east_head['revision'])
        self.begin('new-2', cursor=locked['cursor'])
        self.fill_plan('new-2', ('east', 'west'))
        second = self.prepare('new-2')
        self.assertEqual([('west:x', 3), ('east:c', 5)],
                         [(r['item'], r['rank']) for r in second['rows']])
        self.assertEqual('revised', second['rows'][1]['caption'])
        self.assertNotIn('east:ghost', [r['item'] for r in second['rows']])
        self.assertTrue(second['has_more'])
        pub2 = self.publish('new-2')
        self.assertEqual((2, ['east', 'west'], []),
                         (pub2['ordinal'], pub2['coverage'], pub2['excluded']))
        self.begin('new-3', cursor=pub2['cursor'])
        self.fill_plan('new-3', ('east', 'west'))
        self.prepare('new-3')
        pub3 = self.publish('new-3')
        self.assertEqual(['east:d', 'east:e'], [r['item'] for r in pub3['rows']])
        self.assertTrue(pub3['cursor'])
        self.begin('new-4', cursor=pub3['cursor'])
        self.fill_plan('new-4', ('east', 'west'))
        self.prepare('new-4')
        pub4 = self.publish('new-4')
        self.assertEqual(['west:y'], [r['item'] for r in pub4['rows']])
        self.assertIsNone(pub4['cursor'])
        self.expect('query_exhausted', 'page.begin', query='q', audience=EDITOR,
                    plan='new-5', cursor=pub4['cursor'])
        # refill never touched the empty revision 3
        self.assertEqual([2, 2], sorted(r['revision'] for r in self.table('switch_pins')))

    def test_caption_change_alone_ends_the_reusable_prefix(self):
        # west revision 2 keeps only its rank 9 authority row plus the east shadow
        west_rev2 = [rec('west:y', 9), rec('east:ghost', 0)]
        self.grant_and_open_with_west_excluded()
        self.build_two_published_pages_and_two_drafts()
        self.expect('revision_pinned_available', 'inventory.install', shard='east',
                    revision=2, rows=EAST_REV2)
        self.expect('revision_pinned_available', 'inventory.install', shard='west',
                    revision=2, rows=west_rev2)
        self.expect('shard_online', 'inventory.availability', shard='west', state_to='online')
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        # page 1 (a,b) survives; page 2 falls out solely because c's caption changed old->revised
        self.assertEqual(1, locked['kept_ordinal'])
        self.begin('new-2', cursor=locked['cursor'])
        self.fill_plan('new-2', ('east', 'west'))
        second = self.prepare('new-2')
        self.assertEqual([('east:c', 5), ('east:d', 7)],
                         [(r['item'], r['rank']) for r in second['rows']])
        self.assertEqual(['revised', 'east:d'], [r['caption'] for r in second['rows']])

    def test_switch_waits_while_a_roster_shard_is_offline_and_old_plan_still_publishes(self):
        self.grant_and_open_with_west_excluded()
        page1, page2 = self.build_two_published_pages_and_two_drafts()
        # east stays on revision 1 and goes offline; west recovers to revision 2
        self.expect('shard_offline', 'inventory.availability', shard='east', state_to='offline')
        self.expect('revision_pinned_available', 'inventory.install', shard='west',
                    revision=2, rows=WEST_REV2)
        self.expect('shard_online', 'inventory.availability', shard='west', state_to='online')
        waiting = self.expect('switch_waiting', 'query.switch', query='q', audience=EDITOR)
        self.assertEqual(['east'], waiting['unavailable'])
        # waiting is a committed refusal: no lock rows, and it can be retried
        self.assertEqual([], self.table('query_switches'))
        self.assertEqual([], self.table('switch_pins'))
        self.expect('switch_waiting', 'query.switch', query='q', audience=EDITOR)
        # the prepared old plan remains publishable on the original pinned revision while waiting
        terminal = self.publish('p3')
        self.assertEqual(['east:e'], [r['item'] for r in terminal['rows']])
        # once east is readable again the same command family succeeds and keeps page 1
        self.expect('shard_online', 'inventory.availability', shard='east', state_to='online')
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        self.assertEqual((1, {'east': 1, 'west': 2}), (locked['kept_ordinal'], locked['pins']))
        self.assert_replay()

    def test_no_kept_page_restarts_at_first_page_with_new_cursor(self):
        # changing the caption of a rank-1 row invalidates the first published page itself
        self.grant_and_open_with_west_excluded()
        self.begin('p1')
        self.fill_plan('p1')
        self.prepare('p1')
        self.publish('p1')
        changed = [dict(row, caption='changed') if row['item'] == 'east:a' else row for row in EAST_REV2]
        self.expect('revision_pinned_available', 'inventory.install', shard='east',
                    revision=2, rows=changed)
        self.expect('revision_pinned_available', 'inventory.install', shard='west',
                    revision=2, rows=WEST_REV2)
        self.expect('shard_online', 'inventory.availability', shard='west', state_to='online')
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        self.assertEqual(0, locked['kept_ordinal'])
        self.assertEqual([None, None], locked['boundary'])
        self.assertIsNotNone(locked['cursor'])
        restarted = self.begin('again-1', cursor=locked['cursor'])
        self.assertEqual((0, [None, None]), (restarted['base'], restarted['boundary']))
        self.fill_plan('again-1', ('east', 'west'))
        first = self.prepare('again-1')
        self.assertEqual(['east:a', 'east:b'], [r['item'] for r in first['rows']])
        self.assertEqual('changed', first['rows'][0]['caption'])

    def test_switch_denied_for_complete_contracts_and_unknown_readers(self):
        self.grant_and_open_with_west_excluded()
        self.expect('shard_online', 'inventory.availability', shard='west', state_to='online')
        self.expect('query_granted', 'query.grant', grant_id='full', authority='catalog-registrar',
                    audience='catalog', mode='complete', roster=ROSTER)
        self.expect('snapshot_open', 'query.open', query='full-q', grant_id='full',
                    audience='catalog', floor=0, ceiling=99, limit_rows=2)
        self.expect('switch_denied', 'query.switch', query='full-q', audience='catalog')
        self.expect('switch_access_denied', 'query.switch', query='q', audience='catalog')
        self.expect('switch_access_denied', 'query.switch', query='missing', audience=EDITOR)

    def test_export_replay_reproduces_switch_refusals_reissued_pages_and_old_receipts(self):
        self.grant_and_open_with_west_excluded()
        page1, page2 = self.build_two_published_pages_and_two_drafts()
        # one waiting refusal before recovery is part of the exported history
        self.expect('shard_offline', 'inventory.availability', shard='east', state_to='offline')
        self.expect('switch_waiting', 'query.switch', query='q', audience=EDITOR)
        self.expect('shard_online', 'inventory.availability', shard='east', state_to='online')
        self.recover_shards_to_revision_two()
        locked = self.expect('switch_locked', 'query.switch', query='q', audience=EDITOR)
        self.expect('cursor_not_current', 'page.begin', query='q', audience=EDITOR,
                    plan='stale', cursor=page2['cursor'])
        self.expect('publication_not_prepared', 'page.publish', plan='p3', audience=EDITOR)
        recovered = self.expect('publication_recovered', 'page.publish', plan='p2a', audience=EDITOR)
        self.begin('new-2', cursor=locked['cursor'])
        self.fill_plan('new-2', ('east', 'west'))
        self.prepare('new-2')
        reissued = self.publish('new-2')
        self.assertEqual(['west:x', 'east:c'], [r['item'] for r in reissued['rows']])
        # CLI export -> replay into a fresh database reproduces every table and decision
        originals = self.assert_replay()
        self.assertTrue(any(record['op'] == 'query.switch' for record in originals))
        target = self.root / 'cli-rebuilt.sqlite'
        source = self.root / 'originals.json'
        source.write_text(encode(originals), encoding='utf-8')
        self.cli(target, 'replay', str(source))
        self.assertEqual(STORE.inspect(self.db), STORE.inspect(target))
        report = self.cli(target, 'audit')
        self.assertTrue(report['verified'], report)
        # the recovered receipt is present with its original east-only coverage in the replay
        rebuilt_receipt = next(row for row in STORE.inspect(target, 'published_pages')['published_pages']
                               if row['receipt'] == recovered['receipt'])
        self.assertEqual(0, rebuilt_receipt['generation'])
        self.assertEqual(('["east"]', '["west"]'),
                         (rebuilt_receipt['coverage'], rebuilt_receipt['excluded']))
        rebuilt_switch = STORE.inspect(target, 'query_switches')['query_switches']
        self.assertEqual(1, len(rebuilt_switch))
        self.assertEqual(locked['cursor'], rebuilt_switch[0]['cursor'])
        # command journal chain still verifies independently
        self.assertTrue(audit(STORE, target)['verified'])
        roundtrip = export_inputs(STORE, target)
        self.assertEqual(originals, [strict_json(encode(r)) for r in roundtrip])

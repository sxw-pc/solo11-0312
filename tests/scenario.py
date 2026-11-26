from .support import WorkbenchTest


CATALOG = 'catalog'
EDITOR = 'briefing'
ROSTER = ['east', 'north', 'west']


def record(item, rank, caption=None):
    return {'item': item, 'rank': rank, 'caption': caption or item}


class ShardScenario(WorkbenchTest):
    def install(self, shard, rows, revision=1):
        return self.expect('revision_pinned_available', 'inventory.install', shard=shard,
                           revision=revision, rows=rows)

    def availability(self, shard, online):
        state = 'online' if online else 'offline'
        return self.expect('shard_' + state, 'inventory.availability', shard=shard, state_to=state)

    def grants(self, roster=None):
        roster = roster or ROSTER
        self.expect('query_granted', 'query.grant', grant_id='all', authority='catalog-registrar',
                    audience=CATALOG, mode='complete', roster=roster)
        self.expect('query_granted', 'query.grant', grant_id='limited', authority='coverage-editor',
                    audience=EDITOR, mode='delimited', roster=roster, minimum=len(roster) - 1, required=['east'])

    def open(self, query, *, audience=CATALOG, limit=2, exclude=None, floor=0, ceiling=99,
             status='snapshot_open'):
        grant_id = 'all' if audience == CATALOG else 'limited'
        return self.expect(status, 'query.open', query=query, grant_id=grant_id, audience=audience,
                           floor=floor, ceiling=ceiling, limit_rows=limit, exclude=exclude)

    def begin(self, plan, *, query='q', audience=CATALOG, cursor=None):
        return self.expect('page_started', 'page.begin', query=query, plan=plan, audience=audience, cursor=cursor)

    def fill(self, plan, shard, *, audience=CATALOG, batch=2):
        for _ in range(100):
            refill = self.run_op('page.fill', plan=plan, shard=shard, audience=audience, batch=batch)
            if refill['status'] == 'refill_satisfied':
                return refill
            self.assertEqual('refill_more', refill['status'], refill)
        self.fail(f'refill never resolved: {plan}/{shard}')

    def publish(self, plan, audience=CATALOG):
        return self.expect('complete_published' if audience == CATALOG else 'coverage_published',
                           'page.publish', plan=plan, audience=audience)

    def prepare(self, plan, audience=CATALOG):
        return self.expect('page_prepared', 'page.prepare', plan=plan, audience=audience)

    def inventory(self):
        for entry in self.fixture('catalog.json'):
            self.install(entry['shard'], entry['rows'])

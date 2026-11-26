from shardpage.app import STORE
from shardpage.replay import audit, export_inputs, rebuild
from shardpage.store import InputError, encode, strict_json

from .scenario import ShardScenario
from .support import ROOT


class AuditTest(ShardScenario):
    def test_demo_audit_checks_materialized_rows_and_original_command_and_outcome(self):
        demo = self.cli(self.db, 'demo')
        self.assertIn('coverage_published', [record['status'] for record in demo['decisions']])
        self.assertTrue(self.cli(self.db, 'audit')['verified'])
        self.assert_replay()
        missing = self.corrupt('missing.sqlite', 'DELETE FROM published_pages WHERE ordinal=1')
        report = self.cli(missing, 'audit', status=1)
        self.assertFalse(report['verified'])
        self.assertIn('published_pages', [x.get('table') for x in report['differences']])
        altered = self.corrupt('outcome.sqlite', "UPDATE command_journal SET outcome='{}' WHERE seq=2")
        report = self.cli(altered, 'audit', status=1)
        self.assertIn({'kind': 'decision', 'seq': 2}, report['differences'])
        originals = export_inputs(STORE, self.db)
        changed = {**originals[0], 'data': {**originals[0]['data'], 'rows': list(reversed(originals[0]['data']['rows']))}}
        bad_input = self.corrupt('command.sqlite', 'UPDATE command_journal SET command=? WHERE seq=1', (encode(changed),))
        report = self.cli(bad_input, 'audit', status=1)
        self.assertIn({'kind': 'input_or_chain', 'seq': 1}, report['differences'])
        self.assertFalse(any(x['kind'] == 'business_state' for x in report['differences']))

    def test_cli_export_replay_refuses_overwrite_and_rolls_back_failed_commands(self):
        self.cli(self.db, 'demo', '--inputs', str(ROOT / 'fixtures' / 'demo.json'))
        source = self.root / 'originals.json'
        source.write_text(encode(self.cli(self.db, 'export')), encoding='utf-8')
        rebuilt = self.root / 'cli-rebuilt.sqlite'
        self.cli(rebuilt, 'replay', str(source))
        self.assertEqual(self.cli(self.db, 'snapshot'), self.cli(rebuilt, 'snapshot'))
        self.cli(rebuilt, 'replay', str(source), status=2)
        self.assertTrue(audit(STORE, rebuilt)['verified'])
        commands = strict_json(source.read_text(encoding='utf-8'))
        commands[-1]['op'] = 'invalid.broken'
        failed = self.root / 'failed.sqlite'
        with self.assertRaises(InputError):
            rebuild(STORE, failed, commands)
        self.assertFalse(failed.exists())

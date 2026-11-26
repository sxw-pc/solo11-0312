from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from shardpage.app import STORE
from shardpage.replay import audit, export_inputs, rebuild


ROOT = Path(__file__).resolve().parents[1]


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / 'work.sqlite'
        self.tick = 0
        self.serial = 0

    def command(self, op, *, at=None, command_id=None, **data):
        self.serial += 1
        self.tick = self.tick + 1 if at is None else at
        return {'op': op, 'at': self.tick, 'id': command_id or f'command-{self.serial}', 'data': data}

    def run_op(self, op, *, at=None, **data):
        return STORE.execute(self.db, self.command(op, at=at, **data))

    def expect(self, status, op, *, at=None, **data):
        observed = self.run_op(op, at=at, **data)
        self.assertEqual(status, observed['status'], observed)
        return observed

    def table(self, name):
        return STORE.inspect(self.db, name)[name]

    def fixture(self, name):
        return json.loads((ROOT / 'fixtures' / name).read_text(encoding='utf-8-sig'))

    def copy(self, name):
        target = self.root / name
        with STORE.connect(self.db, readonly=True) as source, STORE.connect(target) as dest:
            source.backup(dest)
        return target

    def corrupt(self, name, statement, params=()):
        target = self.copy(name)
        with closing(sqlite3.connect(target)) as db, db:
            db.execute(statement, params)
        return target

    def cli(self, path, *arguments, status=0):
        env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1')
        env.pop('PYTHONPATH', None)
        proc = subprocess.run([sys.executable, '-B', '-m', 'shardpage', '--db', str(path), *arguments],
                              cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30, env=env)
        self.assertEqual(status, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def assert_replay(self):
        report = audit(STORE, self.db)
        self.assertTrue(report['verified'], report)
        originals = export_inputs(STORE, self.db)
        self.assertTrue(all(set(record) == {'id', 'op', 'at', 'data'} for record in originals))
        target = self.root / 'rebuilt.sqlite'
        rebuilt = rebuild(STORE, target, originals)
        self.assertEqual(report['state_digest'], rebuilt['state_digest'])
        self.assertEqual(STORE.inspect(self.db), STORE.inspect(target))
        self.assertEqual(report, audit(STORE, target))
        return originals

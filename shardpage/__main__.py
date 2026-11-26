"""Offline workbench entry point."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .app import STORE
from .replay import audit, export_inputs, rebuild
from .store import InputError, strict_json


FIXTURE = Path(__file__).resolve().parent.parent / 'fixtures' / 'demo.json'


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))


def load(path):
    return strict_json(Path(path).read_text(encoding='utf-8-sig'))


def parser_for():
    parser = argparse.ArgumentParser(description=__package__ + ' offline SQLite workbench')
    parser.add_argument('--db', type=Path, required=True)
    tasks = parser.add_subparsers(dest='task', required=True)
    groups = {}
    for operation in sorted(STORE.operations):
        group, action = operation.split('.')
        groups.setdefault(group, []).append(action)
    for group, actions in groups.items():
        sub = tasks.add_parser(group, help='business operations on ' + group)
        sub.add_argument('action', choices=actions)
        sub.add_argument('--id', required=True)
        sub.add_argument('--at', type=int, required=True)
        data = sub.add_mutually_exclusive_group(required=True)
        data.add_argument('--data', help='command data as JSON object')
        data.add_argument('--file', help='file containing one command data object')
    fixture = tasks.add_parser('demo', help='run the bundled original inputs on an empty database')
    fixture.add_argument('--inputs', type=Path, default=FIXTURE)
    tasks.add_parser('audit', help='compare rebuilt decisions and materialized business state')
    tasks.add_parser('export', help='print the original input array to stdout')
    replay = tasks.add_parser('replay', help='build a new database from original input JSON')
    replay.add_argument('inputs', type=Path)
    snapshot = tasks.add_parser('snapshot', help='print persisted business tables')
    snapshot.add_argument('table', nargs='?', choices=STORE.tables)
    return parser


def main():
    options = parser_for().parse_args()
    path = options.db
    try:
        if options.task == 'audit':
            report = audit(STORE, path)
            print_json(report)
            return 0 if report['verified'] else 1
        if options.task == 'snapshot':
            print_json(STORE.inspect(path, options.table))
        elif options.task == 'export':
            print_json(export_inputs(STORE, path))
        elif options.task == 'replay':
            print_json(rebuild(STORE, path, load(options.inputs)))
        elif options.task == 'demo':
            commands = load(options.inputs)
            if not isinstance(commands, list) or not commands:
                raise InputError('demo requires a nonempty input array')
            if path.exists():
                raise InputError('demo requires a new database path')
            rebuild(STORE, path, commands)
            with STORE.connect(path, readonly=True) as db:
                decisions = [strict_json(row['outcome']) for row in db.execute(
                    'SELECT outcome FROM command_journal ORDER BY seq')]
            print_json({'commands': len(decisions), 'decisions': decisions})
        else:
            data = load(options.file) if options.file else strict_json(options.data)
            print_json(STORE.execute(path, {'op': f'{options.task}.{options.action}',
                                           'id': options.id, 'at': options.at, 'data': data}))
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print_json({'status': 'input_error', 'detail': str(error)})
        return 2


if __name__ == '__main__':
    sys.exit(main())

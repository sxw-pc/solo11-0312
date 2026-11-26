"""Rebuild independently from original commands, then compare with disk."""

from pathlib import Path
import sqlite3

from .store import InputError, all_rows, digest, encode, strict_json


def export_inputs(store, path):
    with store.connect(path, readonly=True) as db, store.transaction(db):
        return [strict_json(row['command']) for row in all_rows(
            db, 'SELECT command FROM command_journal ORDER BY seq')]


def rebuild(store, path, commands):
    if not isinstance(commands, list):
        raise InputError('original inputs must be a JSON array')
    target = Path(path)
    with target.open('xb'):
        pass
    try:
        with store.connect(target) as db:
            store.initialize(db)
            with store.transaction(db, write=True):
                decisions = [store.apply(db, command) for command in commands]
                if any(outcome.get('duplicate') for outcome in decisions):
                    raise InputError('original input stream repeats a command identifier')
                return {'commands': len(decisions), 'state_digest': digest(store.snapshot(db))}
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def audit(store, path):
    differences = []
    count = 0
    try:
        with store.connect(path, readonly=True) as original, store.transaction(original):
            journal = all_rows(original, 'SELECT * FROM command_journal ORDER BY seq')
            count = len(journal)
            actual = store.snapshot(original)
            with store.connect(':memory:') as rebuilt:
                store.initialize(rebuilt)
                with store.transaction(rebuilt, write=True):
                    for row in journal:
                        try:
                            outcome = store.apply(rebuilt, strict_json(row['command']))
                        except (ValueError, sqlite3.Error, TypeError, KeyError) as error:
                            differences.append({'seq': row['seq'], 'kind': 'command', 'detail': str(error)})
                            break
                        if (outcome['seq'] != row['seq'] or outcome['command_id'] != row['identifier']
                                or encode(outcome) != row['outcome']):
                            differences.append({'seq': row['seq'], 'kind': 'decision'})
                    expected_journal = all_rows(rebuilt, 'SELECT * FROM command_journal ORDER BY seq')
                    for observed, expected in zip(journal, expected_journal):
                        if (observed['chain'] != expected['chain'] or observed['command'] != expected['command']):
                            differences.append({'seq': observed['seq'], 'kind': 'input_or_chain'})
                    expected_state = store.snapshot(rebuilt)
            for table in store.tables:
                if actual[table] != expected_state[table]:
                    differences.append({'kind': 'business_state', 'table': table,
                                        'actual_rows': len(actual[table]),
                                        'expected_rows': len(expected_state[table]),
                                        'actual_digest': digest(actual[table]),
                                        'expected_digest': digest(expected_state[table])})
            return {'verified': not differences, 'commands': count, 'tables': len(actual),
                    'state_digest': digest(actual), 'rebuilt_digest': digest(expected_state),
                    'differences': differences}
    except (sqlite3.Error, ValueError, OSError) as error:
        differences.append({'kind': 'database', 'detail': str(error)})
        return {'verified': False, 'commands': count, 'differences': differences}

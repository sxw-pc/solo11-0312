"""Durable command intake and canonical representations for replay."""

from contextlib import closing, contextmanager
import hashlib
import inspect
import json
from pathlib import Path
import re
import sqlite3


class InputError(ValueError):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def strict_json(raw):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise InputError(f'duplicate JSON field: {key}')
            result[key] = value
        return result

    def invalid(value):
        raise InputError(f'invalid JSON number: {value}')

    return json.loads(raw, object_pairs_hook=object_pairs, parse_constant=invalid)


def token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}', value):
        raise InputError(f'invalid identifier: {value!r}')
    return value


def integer(value, low=0, high=10**12):
    if type(value) is not int or not low <= value <= high:
        raise InputError(f'expected integer between {low} and {high}')
    return value


def text(value, limit=4000):
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise InputError(f'expected nonempty text of at most {limit} characters')
    return value


def choice(value, *values):
    if value not in values:
        raise InputError(f'expected one of {values}')
    return value


def identifiers(values, *, empty=False):
    if not isinstance(values, list) or (not values and not empty):
        raise InputError('expected a list of identifiers')
    items = [token(value) for value in values]
    if len(set(items)) != len(items):
        raise InputError('duplicate identifiers')
    return sorted(items)


def one(db, statement, args=()):
    row = db.execute(statement, args).fetchone()
    return dict(row) if row is not None else None


def all_rows(db, statement, args=()):
    return [dict(row) for row in db.execute(statement, args)]


def digest(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def result(status, **fields):
    return {'status': status, **fields}


JOURNAL = '''
CREATE TABLE IF NOT EXISTS command_journal (
    seq INTEGER PRIMARY KEY,
    identifier TEXT NOT NULL UNIQUE,
    command TEXT NOT NULL,
    outcome TEXT NOT NULL,
    chain TEXT NOT NULL
);
'''


class Store:
    def __init__(self, schema, operations):
        self.schema = schema
        self.operations = operations
        self.tables = tuple(sorted(re.findall(r'^CREATE TABLE IF NOT EXISTS (\w+)', schema, re.M)))

    def initialize(self, db):
        db.executescript(JOURNAL + self.schema)

    def connect(self, path, *, readonly=False):
        if readonly:
            path = Path(path).resolve().as_uri() + '?mode=ro'
        db = sqlite3.connect(path, uri=readonly, isolation_level=None, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return closing(db)

    @contextmanager
    def transaction(self, db, *, write=False):
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            yield
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def apply(self, db, command):
        if not isinstance(command, dict) or set(command) != {'id', 'at', 'op', 'data'}:
            raise InputError('command requires id, at, op and data')
        identifier = token(command['id'])
        at = integer(command['at'])
        op = command['op']
        if not isinstance(op, str) or op not in self.operations:
            raise InputError(f'unknown operation {op!r}')
        data = command['data']
        if not isinstance(data, dict):
            raise InputError('command data must be an object')
        raw = encode(command)
        previous = one(db, 'SELECT * FROM command_journal WHERE identifier=?', (identifier,))
        if previous:
            if previous['command'] != raw:
                raise InputError('command identifier already has different input')
            return {**strict_json(previous['outcome']), 'duplicate': True}
        tail = one(db, 'SELECT * FROM command_journal ORDER BY seq DESC LIMIT 1')
        seq = tail['seq'] + 1 if tail else 1
        if tail and at < strict_json(tail['command'])['at']:
            raise InputError('observation clock cannot run backwards')
        handler = self.operations[op]
        try:
            arguments = inspect.signature(handler).bind(db, at, **data)
        except TypeError as error:
            raise InputError(str(error)) from error
        outcome = {**handler(*arguments.args, **arguments.kwargs), 'command_id': identifier, 'seq': seq}
        outcome_raw = encode(outcome)
        chain = digest([tail['chain'] if tail else '', seq, raw, outcome_raw])
        db.execute('INSERT INTO command_journal VALUES (?,?,?,?,?)',
                   (seq, identifier, raw, outcome_raw, chain))
        return outcome

    def execute(self, path, command):
        with self.connect(path) as db:
            self.initialize(db)
            with self.transaction(db, write=True):
                return self.apply(db, command)

    def snapshot(self, db):
        return {table: sorted(all_rows(db, f'SELECT * FROM "{table}"'), key=encode)
                for table in self.tables}

    def inspect(self, path, table=None):
        if table is not None and table not in self.tables:
            raise InputError(f'unknown business table: {table}')
        with self.connect(path, readonly=True) as db, self.transaction(db):
            if table is not None:
                return {table: sorted(all_rows(db, f'SELECT * FROM "{table}"'), key=encode)}
            return self.snapshot(db)

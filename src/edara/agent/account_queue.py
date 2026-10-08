"""Cross-process fair execution slots; these records never own or settle money."""
from __future__ import annotations
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
from functools import wraps
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid

from .store_v2 import StateStoreError, _checked_path


class SlotBusy(StateStoreError):
    pass


@contextmanager
def process_lock(path):
    """OS ownership, not a PID or expired timestamp, proves a worker is alive."""
    path = _checked_path(Path(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+b')
    try:
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise SlotBusy('Another process owns this execution slot.') from error
        yield
    finally:
        handle.close()


def lock_owned(path):
    if not Path(path).exists():
        return False
    try:
        with process_lock(path):
            return False
    except SlotBusy:
        return True


class SharedQueue:
    """FIFO among eligible waiters; one paid call per run across all accounts."""
    def __init__(self, root, *, clock=time.time, sleep=time.sleep):
        self.root = _checked_path(Path(root))
        if not self.root.is_absolute():
            raise StateStoreError('Shared queue needs an absolute directory.')
        self.root.mkdir(parents=True, exist_ok=True)
        self.clock, self.sleep = clock, sleep
        with self._db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT UNIQUE NOT NULL, run TEXT NOT NULL, resource TEXT NOT NULL, phase TEXT NOT NULL, created REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS cooldowns (resource TEXT PRIMARY KEY, until_time REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS account_limits (account TEXT PRIMARY KEY, max_requests INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS accounts (endpoint TEXT, credential_name TEXT, account TEXT NOT NULL, PRIMARY KEY(endpoint,credential_name))')

    @contextmanager
    def _db(self):
        db = sqlite3.connect(str(self.root / 'slots.sqlite3'), timeout=30)
        try:
            db.execute('PRAGMA busy_timeout=30000')
            with db:
                yield db
        finally:
            db.close()

    def register_accounts(self, accounts):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in accounts:
                key = (row['base_url'].rstrip('/'), row['api_key_env'])
                current = db.execute('SELECT account FROM accounts WHERE endpoint=? AND credential_name=?', key).fetchone()
                if current is not None and current[0] != row['account_id']:
                    raise StateStoreError('Shared account mapping differs from an existing batch.')
                db.execute('INSERT OR IGNORE INTO accounts VALUES (?,?,?)', (*key,row['account_id']))
                limit = row.get('max_requests',2)
                old = db.execute('SELECT max_requests FROM account_limits WHERE account=?',(row['account_id'],)).fetchone()
                if old is not None and old[0] != limit:
                    raise StateStoreError('Shared account limit differs from an existing batch.')
                db.execute('INSERT OR IGNORE INTO account_limits VALUES (?,?)',(row['account_id'],limit))

    def _owner_path(self, owner):
        return self.root / 'owners' / (owner + '.lock')

    def _reap(self, db):
        for identifier, owner in db.execute("SELECT id,owner FROM tickets WHERE phase IN ('waiting','active')").fetchall():
            if not lock_owned(self._owner_path(owner)):
                db.execute("UPDATE tickets SET phase='abandoned' WHERE id=?", (identifier,))

    def cooldown(self, resource, retry_after):
        if retry_after is None:
            return
        try:
            seconds = float(retry_after)
            until = self.clock() + max(0, seconds)
        except (TypeError, ValueError):
            try:
                date = parsedate_to_datetime(str(retry_after))
                until = date.replace(tzinfo=timezone.utc).timestamp() if date.tzinfo is None else date.timestamp()
            except (TypeError, ValueError, OverflowError):
                return
        if not math.isfinite(until):
            return
        with self._db() as db:
            db.execute('INSERT INTO cooldowns VALUES (?,?) ON CONFLICT(resource) DO UPDATE SET until_time=max(until_time,excluded.until_time)', (resource, until))

    @contextmanager
    def acquire(self, run, resource, *, check=lambda: None):
        if not isinstance(run, str) or not run or not (resource == 'heavy' or resource.startswith('account:')):
            raise StateStoreError('Execution slot identity is invalid.')
        owner = uuid.uuid4().hex
        with process_lock(self._owner_path(owner)):
            with self._db() as db:
                row = db.execute("INSERT INTO tickets(owner,run,resource,phase,created) VALUES (?,?,?,'waiting',?)", (owner, run, resource, self.clock()))
                identifier = row.lastrowid
            try:
                while True:
                    check()
                    admitted = False
                    with self._db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        self._reap(db)
                        active = db.execute("SELECT run,resource FROM tickets WHERE phase='active'").fetchall()
                        if resource == 'heavy':
                            eligible = [i for i, in db.execute("SELECT id FROM tickets WHERE phase='waiting' AND resource='heavy' ORDER BY id")]
                            capacity = not any(name == 'heavy' for _, name in active)
                        else:
                            account_active = [(run_id,name) for run_id,name in active if name.startswith('account:')]
                            busy = {run_id for run_id,_ in account_active}
                            limits = dict(db.execute('SELECT account,max_requests FROM account_limits'))
                            cooling = dict(db.execute('SELECT resource,until_time FROM cooldowns'))
                            waiting = db.execute("SELECT id,run,resource FROM tickets WHERE phase='waiting' AND resource LIKE 'account:%' ORDER BY id").fetchall()
                            eligible = [i for i,run_id,name in waiting if run_id not in busy
                                and sum(n == name for _,n in account_active) < limits.get(name.removeprefix('account:'),2)
                                and cooling.get(name,0) <= self.clock()]
                            capacity = len(account_active) < 2
                        if capacity and eligible and eligible[0] == identifier:
                            db.execute("UPDATE tickets SET phase='active' WHERE id=?", (identifier,))
                            admitted = True
                    if admitted:
                        check()
                        yield
                        break
                    self.sleep(0.1)
            finally:
                with self._db() as db:
                    db.execute("UPDATE tickets SET phase='finished' WHERE id=? AND phase IN ('waiting','active')", (identifier,))

    def snapshot(self):
        with self._db() as db:
            return dict(tickets=[dict(zip(('id','owner','run','resource','phase','created'), row))
                                 for row in db.execute('SELECT * FROM tickets ORDER BY id')],
                        cooldowns=dict(db.execute('SELECT resource,until_time FROM cooldowns')))


class RequestGate:
    def __init__(self, queue, run, account, *, check=lambda: None):
        self.queue, self.run = queue, run
        self.resource, self.check = 'account:' + account, check

    def acquire(self):
        return self.queue.acquire(self.run, self.resource, check=self.check)

    def retry_after(self, value):
        self.queue.cooldown(self.resource, value)


def _batch_binding():
    value = os.environ.get('EDARA_BATCH_BINDING')
    if not value:
        return None
    from .batch import read_binding
    return read_binding(Path(value))


def _check_binding(binding):
    from .batch import verify_sources
    from .cooperative_pause import check_pause, PauseRequested
    verify_sources(binding)
    if (Path(binding['manifest']['batch_dir']) / 'pause.json').exists():
        raise PauseRequested('Batch pause requested before a new external operation.')
    check_pause()


def request_gate_for(run_dir, setting):
    binding = _batch_binding()
    if binding is None:
        return None
    entry = next((row for row in binding['manifest']['entries'] if Path(row['run_dir']) == Path(run_dir)), None)
    if entry is None:
        raise StateStoreError('Run is outside its batch binding.')
    match = [row for row in binding['manifest']['accounts']
             if row['base_url'].rstrip('/') == setting['base_url'].rstrip('/')
             and row['api_key_env'] == setting['api_key_env']]
    if len(match) != 1:
        raise StateStoreError('Batch lacks one explicit provider account binding.')
    queue = SharedQueue(binding['manifest']['shared_root'])
    queue.register_accounts(binding['manifest']['accounts'])
    return RequestGate(queue, str(Path(run_dir).resolve()), match[0]['account_id'],
                       check=lambda: _check_binding(binding))


@contextmanager
def heavy_slot():
    binding = _batch_binding()
    if binding is None:
        yield
        return
    run = os.environ.get('EDARA_BATCH_RUN_DIR')
    if not run or run not in [r['run_dir'] for r in binding['manifest']['entries']]:
        raise StateStoreError('Heavy work lacks its batch run identity.')
    queue = SharedQueue(binding['manifest']['shared_root'])
    with queue.acquire(run, 'heavy', check=lambda: _check_binding(binding)):
        yield


def heavy_work(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with heavy_slot():
            return function(*args, **kwargs)
    return wrapped

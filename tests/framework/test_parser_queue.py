"""Exercise the actual cross-process slot without loading parser models."""
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService, RuntimeControlError
from edara.framework.p1a.db import Database
from edara.framework.p1a.docling_child import parser_slot
from edara.framework.p1a.parser import DoclingParser


def until(predicate):
    deadline=time.monotonic()+5
    while not predicate():
        assert time.monotonic()<deadline,'Local child failed to reach its checkpoint'
        time.sleep(0.01)


def make_parser(tmp_path, **kwargs):
    resources=tmp_path/'resources';resources.mkdir(exist_ok=True)
    return DoclingParser(sys.executable,resources,tmp_path,'0'*64,**kwargs)


def test_three_processes_queue_at_single_slot_and_release_after_exit(tmp_path):
    slot=tmp_path/'slot';slot.mkdir()
    script="""
import json,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from edara.framework.p1a.docling_child import parser_slot
with parser_slot(Path(sys.argv[2]),timeout=5):
    start=time.monotonic()
    Path(sys.argv[3]+'.entered').touch()
    time.sleep(0.2)
    Path(sys.argv[3]).write_text(json.dumps([start,time.monotonic()]))
"""
    processes=[]
    try:
        with parser_slot(slot,timeout=1):
            for i in range(3):
                processes.append(subprocess.Popen([sys.executable,'-B','-c',script,
                    str(Path(__file__).resolve().parents[2]/'src'),str(slot),str(tmp_path/str(i))]))
            time.sleep(0.25)
            assert not list(tmp_path.glob('*.entered'))
        for process in processes:assert process.wait(timeout=5)==0
        periods=sorted(json.loads((tmp_path/str(i)).read_text()) for i in range(3))
        assert all(a[1]<=b[0] for a,b in zip(periods,periods[1:]))
        with parser_slot(slot,timeout=0.1):pass
    finally:
        for process in processes:
            if process.poll() is None:process.kill()
            process.wait(timeout=5)


def test_queue_time_does_not_consume_parse_deadline(tmp_path):
    parser=make_parser(tmp_path,timeout=0.25,queue_timeout=2)
    script="import sys,time;from pathlib import Path;time.sleep(0.5);Path(sys.argv[1]).touch();time.sleep(0.1)"
    with subprocess.Popen([sys.executable,'-B','-c',script,str(tmp_path/'child.json')]) as process:
        try:parser._wait_for_child(process,tmp_path)
        finally:
            if process.poll() is None:process.kill()
            process.wait(timeout=5)


def test_real_child_queue_timeout_is_bounded_and_does_not_steal_slot(tmp_path):
    parser=make_parser(tmp_path,queue_timeout=0.15)
    with parser_slot(parser.slot,timeout=1):
        with pytest.raises(FrameworkError) as caught:
            parser._convert(b'%PDF fixture',parser.identity.model_dump(mode='json'),parser.root/'result.json')
        assert caught.value.code=='parser_queue_timeout'
    with parser_slot(parser.slot,timeout=0.1):pass


def test_running_parse_keeps_its_own_timeout(tmp_path):
    parser=make_parser(tmp_path,timeout=0.1,queue_timeout=2)
    (tmp_path/'child.json').touch()
    with subprocess.Popen([sys.executable,'-B','-c','import time;time.sleep(5)']) as process:
        try:
            with pytest.raises(FrameworkError) as caught:parser._wait_for_child(process,tmp_path)
            assert caught.value.code=='parse_timeout'
        finally:
            process.kill();process.wait(timeout=5)


def test_pause_cancels_real_queued_child_without_a_call(tmp_path):
    parser=make_parser(tmp_path,queue_timeout=4)
    db=Database(tmp_path/'research.db')
    failures=[]
    try:
        with execution_scope(db,kind='parser-queue-fixture',config={'mode':'fake'},budget_microusd=0) as execution:
            def pause():
                try:
                    until(lambda:bool(list(parser.root.glob('docling-*/request.json'))))
                    conn=sqlite3.connect(db.path);conn.row_factory=sqlite3.Row
                    try:
                        state=RuntimeService(conn).get_execution(execution['execution_id'])
                        RuntimeService(conn).control(execution['execution_id'],'pause',
                            expected_control_revision=state['control_revision'],idempotency_key='pause-parser-queue')
                    finally:conn.close()
                except Exception as error:failures.append(error)
            worker=threading.Thread(target=pause)
            with parser_slot(parser.slot,timeout=1):
                worker.start()
                try:
                    with pytest.raises(RuntimeControlError):
                        parser._convert(b'%PDF fixture',parser.identity.model_dump(mode='json'),parser.root/'result.json')
                finally:worker.join(timeout=5)
            assert not worker.is_alive() and not failures
            assert db.fetchone("SELECT COUNT(*) AS n FROM events WHERE kind='fake_call'")['n']==0
            assert not list(parser.root.glob('docling-*'))
    finally:db.close()

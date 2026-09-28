"""Fixed parser child lifecycle and result verification, without Docling assets."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from edara import pdf_process as p
from edara.stage1_docling import DoclingConfig


SYNTHETIC = '''
import os,sys
from edara import stage1_docling as d
assert 'DEEPSEEK_API_KEY' not in os.environ and 'GLM_API_KEY' not in os.environ
assert os.environ['HF_HUB_OFFLINE']=='1'
def parse(path,config,**kwargs):
    import hashlib
    import numpy
    from pathlib import Path
    assert Path.home()==Path(os.environ['TEMP'])
    return d.DoclingParseResult(input_path=path.name,input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        parser_version=d.DOCLING_REQUESTED_VERSION,status='succeeded',text='# Method\\nSynthetic complete text.',
        sections=config.sections,max_chars=config.max_chars,document_text_sha256='a'*64)
d.parse_local_pdf=parse
from edara.pdf_worker import main
raise SystemExit(main())
'''


def child(monkeypatch,code):
    original=subprocess.Popen
    calls=[]
    def launch(args,**kwargs):
        assert args[:3]==[sys.executable,'-I','-B'] and args[3]=='-c'
        assert 'edara.pdf_worker' in args[4] and 'sys.path.insert' in args[4]
        source_root = repr(str(Path(p.__file__).resolve().parent.parent))
        process=original([sys.executable,'-I','-B','-c',
            'import sys;sys.path.insert(0,'+source_root+');'+code],**kwargs)
        calls.append(process)
        return process
    monkeypatch.setattr(p.subprocess,'Popen',launch)
    return calls


def pdf(tmp_path):
    path=tmp_path/'synthetic.pdf';path.write_bytes(b'%PDF-synthetic-local-input')
    return path


def test_isolated_worker_preflight_uses_current_package_root(monkeypatch):
    class Completed:
        returncode = 0
        stdout = 'edara.pdf_worker\n'
        stderr = ''
    seen = {}
    monkeypatch.setattr(p.subprocess, 'run', lambda command, **kwargs: (seen.setdefault('command', command), Completed())[1])
    result = p.parser_runtime_preflight()
    assert result['status'] == 'available'
    assert seen['command'][:3] == [sys.executable, '-I', '-B']
    assert 'edara.pdf_worker' in seen['command'][4]


def test_fixed_child_success_has_verified_text_no_keys_and_exits_per_paper(tmp_path,monkeypatch):
    calls=child(monkeypatch,SYNTHETIC)
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-secret')
    monkeypatch.setenv('GLM_API_KEY','synthetic-secret')
    root=tmp_path/'processes'
    for _ in range(2):
        result=p.parse_isolated_pdf(pdf(tmp_path),DoclingConfig(max_chars=750000),process_root=root)
        assert result.usable,result.error
        assert result.text.endswith('complete text.')
    assert len({c.pid for c in calls})==2 and all(c.poll()==0 for c in calls)
    assert not list(root.glob('tmp-*'))
    records=[json.loads(f.read_bytes()) for f in root.glob('*.json')]
    assert len(records)==2 and all(r['child_exited'] and r['elapsed_seconds']>0 for r in records)
    if sys.platform=='win32':
        assert all(r['child_peak_working_set_bytes']>10*1024*1024 for r in records)


@pytest.mark.parametrize('fault',['exit','timeout','malformed','identity','empty'])
def test_failed_child_isolated_and_next_paper_can_parse(tmp_path,monkeypatch,fault):
    codes={
        'exit':'raise SystemExit(7)',
        'timeout':'import time;time.sleep(30)',
        'malformed':"import sys,json;from pathlib import Path;r=json.loads(sys.stdin.readline());Path(r['result_path']).write_text('{}')",
        'identity':SYNTHETIC.replace("input_sha256=hashlib.sha256(path.read_bytes()).hexdigest()","input_sha256='0'*64"),
        'empty':SYNTHETIC.replace("text='# Method\\nSynthetic complete text.'","text=''"),
    }
    with monkeypatch.context() as patch:
        calls=child(patch,codes[fault])
        if fault=='timeout':patch.setattr(p,'TIMEOUT_SECONDS',.2)
        result=p.parse_isolated_pdf(pdf(tmp_path),process_root=tmp_path/'processes')
        assert result.status=='failed' and not result.usable
        assert all(c.poll() is not None for c in calls)
        if fault=='timeout':assert result.error=='parser_process_timeout'
    child(monkeypatch,SYNTHETIC)
    assert p.parse_isolated_pdf(pdf(tmp_path),process_root=tmp_path/'processes').usable


def test_actual_package_child_reports_missing_optional_dependency(tmp_path,monkeypatch):
    monkeypatch.setenv('EDARA_DOCLING_ARTIFACTS_PATH','')
    result=p.parse_isolated_pdf(pdf(tmp_path),process_root=tmp_path/'processes')
    assert result.status=='unavailable' and result.error in {'dependency_missing','resources_missing'}
    assert not list((tmp_path/'processes').glob('tmp-*'))


@pytest.mark.skipif(sys.platform!='win32',reason='Windows parent hard-termination contract')
def test_parent_hard_termination_ends_its_parser_child(tmp_path):
    started=tmp_path/'child.json'
    child_code="import json,os,sys,time;from pathlib import Path;r=json.loads(sys.stdin.readline());Path("+repr(str(started))+").write_text(str(os.getpid()));time.sleep(30)"
    parent_code='''
import sys,subprocess
from pathlib import Path
sys.path.insert(0,''' + repr(str(Path(p.__file__).resolve().parent.parent)) + ''')
from edara import pdf_process as p
original=subprocess.Popen
p.subprocess.Popen=lambda args,**kwargs:original([sys.executable,'-I','-B','-c',sys.argv[3]],**kwargs)
p.parse_isolated_pdf(Path(sys.argv[1]),process_root=Path(sys.argv[2]))
'''
    parent=subprocess.Popen([sys.executable,'-I','-B','-c',parent_code,str(pdf(tmp_path)),str(tmp_path/'processes'),child_code],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
    import ctypes
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=None
    try:
        deadline=time.monotonic()+15
        while not started.exists() and time.monotonic()<deadline and parent.poll() is None:time.sleep(.05)
        assert started.exists(),'Child did not start under parent job.'
        handle=kernel.OpenProcess(0x100000,False,int(started.read_text()))
        assert handle
        parent.kill();parent.wait(timeout=5)
        assert kernel.WaitForSingleObject(handle,5000)==0,'Parser survived parent termination.'
    finally:
        if parent.poll() is None:parent.kill()
        parent.wait()
        if handle:kernel.CloseHandle(handle)

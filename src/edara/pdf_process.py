"""One fixed local PDF parser process; no shell or general worker protocol."""
from __future__ import annotations
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import fields
from pathlib import Path
from .stage1_docling import DoclingConfig, DoclingParseResult, DoclingUnavailableError, DOCLING_REQUESTED_VERSION, _assert_local_pdf
from .artifacts import atomic_write_json

TIMEOUT_SECONDS = 900


def _peak_memory(handle=None):
    if sys.platform!='win32':return None
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_=[('cb',wintypes.DWORD),('faults',wintypes.DWORD),
                  *[(n,ctypes.c_size_t) for n in ('peak','working','paged_peak','paged','nonpaged_peak','nonpaged','pagefile','pagefile_peak')]]
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.GetCurrentProcess.restype=wintypes.HANDLE
    function=ctypes.WinDLL('psapi',use_last_error=True).GetProcessMemoryInfo
    function.argtypes=[wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD]
    value=Counters();value.cb=ctypes.sizeof(value)
    return value.peak if function(handle or kernel.GetCurrentProcess(),ctypes.byref(value),value.cb) else None


class _ChildLifetime:
    """Windows closes this job on parent death, including hard termination."""
    def __init__(self,process):
        self.handle=None
        if sys.platform!='win32':return
        import ctypes
        from ctypes import wintypes
        class Basic(ctypes.Structure):
            _fields_=[('process_time',ctypes.c_longlong),('job_time',ctypes.c_longlong),('flags',wintypes.DWORD),
                ('minimum',ctypes.c_size_t),('maximum',ctypes.c_size_t),('active',wintypes.DWORD),
                ('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
        class Extended(ctypes.Structure):
            _fields_=[('basic',Basic),('io',ctypes.c_ulonglong*6),('process_memory',ctypes.c_size_t),
                ('job_memory',ctypes.c_size_t),('peak_process',ctypes.c_size_t),('peak_job',ctypes.c_size_t)]
        self.kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype=wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE]
        self.kernel.QueryInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.c_void_p]
        self.kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        self.kernel.OpenProcess.restype=wintypes.HANDLE
        self.kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        self.handle=self.kernel.CreateJobObjectW(None,None)
        info=Extended();info.basic.flags=0x2000 # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not self.kernel.SetInformationJobObject(self.handle,9,ctypes.byref(info),ctypes.sizeof(info)):
            self.close();raise OSError('Cannot establish PDF child lifetime.')
        if not self.kernel.AssignProcessToJobObject(self.handle,int(process._handle)):
            self.close();raise OSError('Cannot bind PDF child to parent lifetime.')

    def memory(self):
        if self.handle is None:return None,[]
        import ctypes
        # venv's python.exe is a launcher. Measure every process in this fixed
        # job so the actual interpreter's native allocations are included.
        data=ctypes.create_string_buffer(8+64*ctypes.sizeof(ctypes.c_size_t))
        if not self.kernel.QueryInformationJobObject(self.handle,3,data,len(data),None):return None,[]
        count=ctypes.c_uint32.from_buffer(data,4).value
        ids=list((ctypes.c_size_t*count).from_buffer(data,8))
        peaks=[]
        for pid in ids:
            handle=self.kernel.OpenProcess(0x410,False,pid)
            if handle:
                try:
                    peak=_peak_memory(handle)
                    if peak is not None:peaks.append(peak)
                finally:self.kernel.CloseHandle(handle)
        return max(peaks,default=None),ids

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle);self.handle=None


def _environment(scratch,resource):
    keep={'SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','SYSTEMDRIVE'}
    env={k:v for k,v in os.environ.items() if k.upper() in keep}
    env.update(TEMP=str(scratch),TMP=str(scratch),TMPDIR=str(scratch),PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',
        USERPROFILE=str(scratch),APPDATA=str(scratch/'appdata'),LOCALAPPDATA=str(scratch/'appdata'),
        HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',
        HF_HOME=str(scratch/'hf'),TORCH_HOME=str(scratch/'torch'),XDG_CACHE_HOME=str(scratch/'cache'),
        EDARA_DOCLING_ARTIFACTS_PATH=resource)
    return env


def parse_isolated_pdf(path,config=None,*,process_root=None):
    cfg=config or DoclingConfig()
    try:source=_assert_local_pdf(Path(path))
    except DoclingUnavailableError:
        return DoclingParseResult(input_path=str(path),status='unavailable',error='input_unavailable',sections=cfg.sections,max_chars=cfg.max_chars)
    source_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    root=Path(process_root) if process_root is not None else Path(tempfile.gettempdir())/'edara-pdf-processes'
    from .agent.store_v2 import _checked_path
    root=_checked_path(root.absolute())
    if sys.platform=='win32' and root.drive.lower()!='d:':raise ValueError('PDF scratch must be on D drive.')
    root.mkdir(parents=True,exist_ok=True)
    identifier=uuid.uuid4().hex
    scratch=root/('tmp-'+identifier);scratch.mkdir()
    request=dict(schema_version='edara.pdf-process/v1',pdf_path=str(source.absolute()),pdf_sha256=source_hash,
        config=dict(mode=cfg.mode,max_chars=cfg.max_chars,sections=list(cfg.sections)),result_path=str(scratch/'result.json'))
    record=dict(schema_version='edara.pdf-process-observation/v1',input_sha256=source_hash,child_pid=None,
        timeout_seconds=TIMEOUT_SECONDS,child_peak_working_set_bytes=None,child_process_ids=[],
        parent_peak_working_set_bytes=_peak_memory(),memory_scope='Largest process peak working set in the fixed parser job, including venv interpreter; sampled.')
    process=None;life=None;start=time.monotonic()
    result=DoclingParseResult(input_path=str(path),input_sha256=source_hash,status='failed',error='parser_process_failed',sections=cfg.sections,max_chars=cfg.max_chars)
    try:
        with (root/(identifier+'.log')).open('wb') as log:
            process=subprocess.Popen([sys.executable,'-I','-B','-m','edara.pdf_worker'],stdin=subprocess.PIPE,
                stdout=log,stderr=subprocess.STDOUT,cwd=scratch,
                env=_environment(scratch,os.environ.get('EDARA_DOCLING_ARTIFACTS_PATH','')),
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform=='win32' else 0)
            record['child_pid']=process.pid
            life=_ChildLifetime(process)
            process.stdin.write((json.dumps(request)+'\n').encode());process.stdin.flush()
            while process.poll() is None:
                peak,ids=life.memory()
                record['child_process_ids']=sorted(set(record['child_process_ids'])|set(ids))
                if peak is not None:record['child_peak_working_set_bytes']=max(peak,record['child_peak_working_set_bytes'] or 0)
                if time.monotonic()-start>=TIMEOUT_SECONDS:
                    result.error='parser_process_timeout';break
                time.sleep(.1)
            if process.poll() is None:
                process.kill();process.wait()
            record['exit_code']=process.returncode
            if process.returncode==0:
                raw=json.loads((scratch/'result.json').read_text(encoding='utf-8'))
                if (set(raw)!={'schema_version','input_sha256','result'} or raw['schema_version']!='edara.pdf-process-result/v1'
                        or raw['input_sha256']!=source_hash or hashlib.sha256(source.read_bytes()).hexdigest()!=source_hash
                        or set(raw['result'])!={f.name for f in fields(DoclingParseResult)}):
                    raise ValueError('Parser process result identity differs.')
                value=raw['result'];value['sections']=tuple(value['sections'])
                if value['actual_chars']!=len(value['text']):raise ValueError('Parser text count differs.')
                candidate=DoclingParseResult(**value)
                if (candidate.input_sha256!=source_hash or candidate.max_chars!=cfg.max_chars or candidate.sections!=cfg.sections
                        or candidate.actual_chars!=len(candidate.text)
                        or candidate.usable and (candidate.parser_version!=DOCLING_REQUESTED_VERSION
                            or candidate.source_text_sha256!=hashlib.sha256(candidate.text.encode()).hexdigest()
                            or candidate.source_evidence_sha256!=candidate.source_text_sha256)
                        or candidate.status=='succeeded' and not candidate.usable
                        or not candidate.usable and bool(candidate.text)):
                    raise ValueError('Parser process result content differs.')
                result=candidate
    except (OSError,ValueError,TypeError,KeyError) as error:
        result.error='parser_process_invalid_result:'+type(error).__name__
    finally:
        if process is not None:
            if process.poll() is None:process.kill()
            process.wait()
            if process.stdin is not None:process.stdin.close()
        if life is not None:life.close()
        record.update(elapsed_seconds=time.monotonic()-start,status=result.status,error=result.error,
            parent_peak_working_set_bytes=_peak_memory(),child_exited=process is None or process.poll() is not None)
        atomic_write_json(root/(identifier+'.json'),record)
        shutil.rmtree(scratch)
    return result

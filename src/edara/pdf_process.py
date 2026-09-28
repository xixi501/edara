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


def parser_fingerprint():
    """Stable identity for the isolated parser implementation and worker."""
    root = _worker_package_root()
    digest = hashlib.sha256()
    for relative in ('edara/pdf_process.py', 'edara/pdf_worker.py', 'edara/stage1_docling.py'):
        path = root / relative
        digest.update(relative.encode('utf-8'))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def parser_config_fingerprint(config=None):
    """Hash the exact parser options passed to the isolated worker."""
    cfg = config if isinstance(config, DoclingConfig) else DoclingConfig(max_chars=750_000)
    payload = json.dumps(cfg.to_payload(), sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(payload).hexdigest()


def _worker_package_root():
    """Return the source package root used by the current runtime.

    The child is deliberately started with ``-I``.  That means inherited
    ``PYTHONPATH`` and user site packages cannot select a different edara
    installation.  Resolve the package root from this loaded module instead.
    """
    root = Path(__file__).resolve().parent.parent
    worker = root / 'edara' / 'pdf_worker.py'
    if not worker.is_file():
        raise RuntimeError('Current runtime does not contain edara.pdf_worker.')
    return root


def _worker_command(*, probe=False):
    root = _worker_package_root()
    bootstrap = (
        'import importlib,runpy,sys;'
        'sys.path.insert(0,' + repr(str(root)) + ');'
        + ("importlib.import_module('edara.pdf_worker');print('edara.pdf_worker')"
           if probe else "runpy.run_module('edara.pdf_worker',run_name='__main__')")
    )
    return [sys.executable, '-I', '-B', '-c', bootstrap]


def _smoke_pdf_bytes():
    """Return one deterministic, tiny PDF for the worker protocol probe."""
    content = b"BT /F1 12 Tf 72 720 Td (E-DARA parser smoke.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    data, offsets = b"%PDF-1.4\n", []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += str(number).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    xref = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    data += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return data


def parser_runtime_preflight(resource_root=None):
    """Verify import isolation and the same stdin worker protocol used live."""
    try:
        completed = subprocess.run(_worker_command(probe=True), capture_output=True,
                                   text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return dict(status='unavailable', reason=type(error).__name__)
    if completed.returncode != 0 or completed.stdout.strip() != 'edara.pdf_worker':
        return dict(status='unavailable', reason='worker_import_failed',
                    stderr=completed.stderr[-500:])
    if resource_root is None:
        return dict(status='available', package_root=str(_worker_package_root()),
                    smoke_status='import_only')
    smoke_root = Path(resource_root).parent / 'edara-parser-preflight'
    smoke_root.mkdir(parents=True, exist_ok=True)
    smoke_pdf = smoke_root / 'smoke.pdf'
    smoke_pdf.write_bytes(_smoke_pdf_bytes())
    previous = os.environ.get('EDARA_DOCLING_ARTIFACTS_PATH')
    os.environ['EDARA_DOCLING_ARTIFACTS_PATH'] = str(resource_root)
    try:
        result = parse_isolated_pdf(
            smoke_pdf, DoclingConfig(max_chars=4096),
            process_root=smoke_root / 'processes',
        )
    finally:
        if previous is None:
            os.environ.pop('EDARA_DOCLING_ARTIFACTS_PATH', None)
        else:
            os.environ['EDARA_DOCLING_ARTIFACTS_PATH'] = previous
        shutil.rmtree(smoke_root, ignore_errors=True)
    if result.error in {'parser_process_failed', 'parser_process_timeout', 'input_unavailable'} or (
        isinstance(result.error, str) and result.error.startswith('parser_process_invalid_result:')
    ) or result.status == 'unavailable':
        return dict(status='unavailable', reason=result.error or 'smoke_unavailable',
                    package_root=str(_worker_package_root()))
    return dict(status='available', package_root=str(_worker_package_root()),
                smoke_status=result.status, smoke_error=result.error,
                parser_fingerprint=parser_fingerprint())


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


def _remove_scratch(path):
    """Remove a parser scratch tree after Windows releases the child handle."""
    last = None
    for _ in range(20):
        try:
            shutil.rmtree(path)
            return
        except PermissionError as error:
            last = error
            time.sleep(.1)
    if last is not None:
        raise last


def parse_isolated_pdf(path,config=None,*,process_root=None):
    cfg=config or DoclingConfig()
    try:source=_assert_local_pdf(Path(path))
    except DoclingUnavailableError:
        return DoclingParseResult(input_path=str(path), parser_version='runtime-'+parser_fingerprint()[:32],
            status='unavailable',error='input_unavailable',sections=cfg.sections,max_chars=cfg.max_chars)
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
    result=DoclingParseResult(input_path=str(path),input_sha256=source_hash,
        parser_version='runtime-'+parser_fingerprint()[:32], status='failed',
        error='parser_process_failed',sections=cfg.sections,max_chars=cfg.max_chars)
    try:
        with (root/(identifier+'.log')).open('wb') as log:
            process=subprocess.Popen(_worker_command(),stdin=subprocess.PIPE,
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
        _remove_scratch(scratch)
    return result

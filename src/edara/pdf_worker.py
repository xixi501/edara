"""Private entrypoint for exactly one local Docling conversion."""
import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path


def main():
    request=json.loads(sys.stdin.buffer.readline())
    if set(request)!={'schema_version','pdf_path','pdf_sha256','config','result_path'} or request['schema_version']!='edara.pdf-process/v1':
        raise ValueError('Invalid PDF process request.')
    # Windows is protected by the parent's kill-on-close job. A blocking
    # stdin reader interferes with native DLL initialization on this runtime.
    if sys.platform!='win32':
        parent=os.getppid()
        def watch_parent():
            while os.getppid()==parent:time.sleep(.5)
            os._exit(89)
        threading.Thread(target=watch_parent,daemon=True).start()
    from .stage1_docling import _assert_local_pdf,DoclingConfig,parse_local_pdf
    from .artifacts import atomic_write_json
    source=_assert_local_pdf(Path(request['pdf_path']))
    if hashlib.sha256(source.read_bytes()).hexdigest()!=request['pdf_sha256']:raise ValueError('PDF identity differs.')
    output=Path(request['result_path'])
    if output.parent.resolve()!=Path.cwd().resolve() or output.name!='result.json':raise ValueError('Invalid result location.')
    result=parse_local_pdf(source,DoclingConfig.from_config(request['config']),run_dir=source.parent)
    atomic_write_json(output,dict(schema_version='edara.pdf-process-result/v1',input_sha256=request['pdf_sha256'],result=asdict(result)))
    return 0


if __name__=='__main__':raise SystemExit(main())

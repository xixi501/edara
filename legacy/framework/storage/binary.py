"""Immutable run-owned binary originals, separate from canonical JSON blobs."""
import hashlib
import stat
from .blobs import publish_immutable
from ..domain.science import BinaryBlob
from ..domain.contracts import FrameworkError


class BinaryBlobs:
    def __init__(self, root, run_id):
        self.root, self.run_id = root, run_id

    def put(self, raw, media_type):
        ref = BinaryBlob(run_id=self.run_id, sha256=hashlib.sha256(raw).hexdigest(),
                         size_bytes=len(raw), media_type=media_type)
        path = self.root / (ref.sha256 + ".bin")
        if path.exists():
            self.get(ref)
        else:
            publish_immutable(path, raw)
            self.get(ref)
        return ref

    def get(self, ref):
        if not isinstance(ref, BinaryBlob) or ref.run_id != self.run_id:
            raise FrameworkError("unauthorized", "Binary belongs to another run")
        path = self.root / (ref.sha256 + ".bin")
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise FrameworkError("corrupt_state", "Binary path is a filesystem link")
        raw = path.read_bytes()
        if len(raw) != ref.size_bytes or hashlib.sha256(raw).hexdigest() != ref.sha256:
            raise FrameworkError("corrupt_state", "Binary failed its content binding")
        return raw

"""SHA-256 for immutable run evidence on local and shared filesystems."""
import hashlib
from functools import lru_cache
from pathlib import Path


def _identity(path):
    stat = Path(path).stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _read_hash(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


@lru_cache(maxsize=128)
def _stable_digest(path, identity):
    digest = _read_hash(path)
    after = _identity(path)
    if after == identity:
        return digest
    # Some shared mounts report a new ctime when an unchanged artifact is
    # accessed. Require a second identical digest and stable device, inode,
    # size and mtime before accepting a ctime-only change.
    if after[:4] == identity[:4]:
        repeated = _read_hash(path)
        final = _identity(path)
        if final[:4] == after[:4] and repeated == digest:
            return digest
    raise ValueError('Evidence changed during digest verification')


def stable_filehash(path):
    path = str(Path(path).resolve())
    return _stable_digest(path, _identity(path))

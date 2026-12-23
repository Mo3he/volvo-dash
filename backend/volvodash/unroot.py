"""Run as an ordinary user inside the container.

The container starts as root only to hand the data folder to the user the
dashboard then runs as: the folder's owner, or 1000 when root owns it.
VOLVODASH_UID and VOLVODASH_GID choose another one; VOLVODASH_UID=0 stays root.
Anything that would not work as that user keeps the dashboard running as root,
with a warning, because a dashboard that does not start logs nothing.
"""

import logging
import os
import socket
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

log = logging.getLogger(__name__)


def _target(data: Path) -> tuple[int, int]:
    owner = data.stat()
    uid = int(os.environ.get("VOLVODASH_UID") or owner.st_uid or 1000)
    gid = int(os.environ.get("VOLVODASH_GID") or owner.st_gid or uid)
    return uid, gid


def _hand_over(data: Path, uid: int, gid: int) -> None:
    for folder, _, names in os.walk(data):
        for path in (folder, *(os.path.join(folder, n) for n in names)):
            s = os.lstat(path)
            if (s.st_uid, s.st_gid) != (uid, gid):
                os.chown(path, uid, gid, follow_symlinks=False)


@contextmanager
def _as(uid: int, gid: int) -> Iterator[None]:
    """Act as that user for a moment."""
    groups = os.getgroups()
    os.setgroups([])
    os.setegid(gid)
    try:
        os.seteuid(uid)
        yield
    finally:
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


def _try_out(data: Path, must_read: list[str]) -> None:
    """Raises OSError if something the dashboard needs would not work."""
    for folder in (data, data / "backups"):
        if folder.exists():
            with tempfile.TemporaryFile(dir=folder):
                pass
    for path in data.glob("*.db*"):
        with open(path, "r+b"):
            pass
    for name in must_read:
        with open(name, "rb"):
            pass
    host, port = os.environ.get("HOST", "0.0.0.0"), int(os.environ.get("PORT", "8000"))
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        try:
            s.bind((host, port))
        except PermissionError:
            raise
        except OSError:
            pass  # in use, or a name: the same for every user


def drop_root(data: Path) -> None:
    if os.environ.get("VOLVODASH_DROP_ROOT") != "1" or os.geteuid() != 0:
        return
    must_read = [p for p in (os.environ.get("VOLVODASH_TLS_CERT"), os.environ.get("VOLVODASH_TLS_KEY")) if p]
    try:
        data.mkdir(parents=True, exist_ok=True)
        uid, gid = _target(data)
        if uid == 0:
            return
        with _as(uid, gid):
            pass  # allowed to switch at all? Else the folder stays as it is
        _hand_over(data, uid, gid)
        with _as(uid, gid):
            _try_out(data, must_read)
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)
    except (OSError, ValueError, OverflowError) as e:
        log.warning("Still running as root: %s", e)
        return
    os.environ["HOME"] = str(data)
    log.info("Running as user %d, group %d", uid, gid)

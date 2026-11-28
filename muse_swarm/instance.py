"""One muse_swarm process per data directory."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

from muse_swarm.secure import ensure_private_dir


class InstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def acquire(self) -> None:
        ensure_private_dir(self.path.parent)
        handle = open(self.path, "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise SystemExit("已有一个 muse_swarm 进程在运行。") from None
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._handle = handle

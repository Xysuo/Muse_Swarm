"""JSON state isolated by team, channel, and thread root id."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from muse_swarm.guard import parse_dt
from muse_swarm.logging_setup import get_logger
from muse_swarm.secure import secure_write_text

PROCESSED_CAP = 5000
logger = get_logger()
_MISSING = object()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class StateStore:
    def __init__(self, path: Any, *, timeout_seconds: int = 7200) -> None:
        self.path = Path(path)
        self.timeout_seconds = timeout_seconds
        self.data: dict[str, Any] = {}
        self._processed: set[str] = set()
        self._base: dict[str, Any] | None = None
        self._thread_lock = threading.Lock()
        self._lock_path = self.path.with_name(self.path.name + ".lock")
        self.reload()

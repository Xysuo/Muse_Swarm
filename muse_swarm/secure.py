"""Private files and directories for tokens and state."""

from __future__ import annotations

import os
from pathlib import Path


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.chmod(0o700)
    return path


def secure_write_text(path: Path, text: str) -> None:
    """Atomically write text with mode 600. Parent directory becomes mode 700."""
    ensure_private_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def prepare_runtime_dirs(data_dir: Path) -> None:
    ensure_private_dir(data_dir)
    for name in ("config", "data", "logs", "state"):
        ensure_private_dir(data_dir / name)

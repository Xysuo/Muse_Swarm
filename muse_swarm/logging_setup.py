"""Logging that never writes tokens, secrets, or bearer credentials."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

_BEARER = re.compile(
    r"(?i)((?:authorization\s*[:=]\s*)?bearer\s+)[A-Za-z0-9\-._~+/]+=*"
)
_NAMED_SECRET = re.compile(
    r"(?i)\b(access_token|refresh_token|id_token|client_secret|device_code)"
    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,}&]+)"
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")


def redact(text: str) -> str:
    if not text:
        return text
    cleaned = _BEARER.sub(r"\1[REDACTED]", text)
    cleaned = _NAMED_SECRET.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _JWT.sub("[REDACTED_JWT]", cleaned)
    return cleaned


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.args:
                record.msg = record.msg % record.args
                record.args = ()
        except Exception:
            record.args = ()
        record.msg = redact(str(record.msg))
        return True


def configure_logging(log_path: Path | None = None, *, verbose: bool = False) -> logging.Logger:
    logger = logging.getLogger("muse_swarm")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    redactor = RedactFilter()

    stream = logging.StreamHandler()
    stream.setLevel(logging.DEBUG if verbose else logging.INFO)
    stream.setFormatter(formatter)
    stream.addFilter(redactor)
    logger.addHandler(stream)

    if log_path is not None:
        log_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        log_path.parent.chmod(0o700)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redactor)
        logger.addHandler(file_handler)
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass

    logging.getLogger("msal").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger("muse_swarm")

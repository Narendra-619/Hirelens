import logging
import sys
import threading
from pathlib import Path

_CONFIGURED = False
_ROTATION_LOCK = threading.Lock()
# Audit files (email, assessment telemetry, LLM calls) are append-only and were
# never rotated. On a long-running deployment they grow without bound and can
# fill the disk, so each is capped and rolled over to a single .1 backup.
DEFAULT_AUDIT_LOG_MAX_BYTES = 5 * 1024 * 1024


def append_audit_log(
    path: Path,
    text: str,
    max_bytes: int = DEFAULT_AUDIT_LOG_MAX_BYTES,
) -> None:
    """Appends ``text`` to a capped audit log, rotating ``path`` to ``path.1``."""
    path = Path(path)
    with _ROTATION_LOCK:
        try:
            if path.exists() and path.stat().st_size >= max_bytes:
                backup = path.with_suffix(path.suffix + ".1")
                backup.unlink(missing_ok=True)
                path.replace(backup)
        except OSError:
            # If the size probe or rename fails, still attempt the append.
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


def configure_logging(level: str = "INFO") -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    root = logging.getLogger()
    root.setLevel(level.upper())
    root.handlers = [handler]
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)

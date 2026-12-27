"""Persistent rolling black-box logging for CortexScope Studio."""

from __future__ import annotations

import logging
import os
import platform
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

LOG_DIR_DEFAULT = Path.home() / ".cortexscope" / "logs"
_LOG_FILENAME = "cortexscope.log"
_LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s"
_MAX_BYTES = 5 * 1024 * 1024
_BACKUP_COUNT = 3

_HOOKS_INSTALLED = False
_ORIG_SYS_EXCEPTHOOK = sys.excepthook
_ORIG_THREAD_EXCEPTHOOK = threading.excepthook


def get_log_dir() -> Path:
    """Return configured log directory (`CORTEXSCOPE_LOG_DIR` or `~/.cortexscope/logs`)."""
    env_dir = os.environ.get("CORTEXSCOPE_LOG_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(os.path.expandvars(env_dir)))
    return LOG_DIR_DEFAULT


def _install_exception_hooks(logger: logging.Logger) -> None:
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            _ORIG_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)
            return
        logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_tb))
        _ORIG_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if issubclass(args.exc_type, SystemExit):
            _ORIG_THREAD_EXCEPTHOOK(args)
            return
        tname = args.thread.name if args.thread is not None else "unknown"
        logger.critical(
            "Uncaught thread exception in %s",
            tname,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
        _ORIG_THREAD_EXCEPTHOOK(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def setup_logging(version: str = "2.11.0", log_dir: Optional[Path] = None) -> logging.Logger:
    """Configure idempotent rotating UTF-8 file logging under `cortexscope` logger."""
    target_dir = Path(log_dir) if log_dir is not None else get_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = (target_dir / _LOG_FILENAME).resolve()

    logger = logging.getLogger("cortexscope")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    reused = False
    for handler in list(logger.handlers):
        if isinstance(handler, RotatingFileHandler):
            existing = Path(handler.baseFilename).resolve()
            if existing == log_path:
                reused = True
                continue
            logger.removeHandler(handler)
            handler.close()

    if not reused:
        fh = RotatingFileHandler(
            str(log_path),
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter(_LOG_FORMAT))
        logger.addHandler(fh)

    _install_exception_hooks(logger)
    logger.info(
        "CortexScope Studio v%s logging started (python=%s, platform=%s, pid=%d, log=%s)",
        version,
        platform.python_version(),
        platform.platform(),
        os.getpid(),
        log_path,
    )
    return logger

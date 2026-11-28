"""Operational logging for the local web UI."""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(path=''):
    logger = logging.getLogger('fdb_web')
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if path:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
        handler = RotatingFileHandler(str(target), maxBytes=2 * 1024 * 1024, backupCount=3, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    else:
        logger.addHandler(logging.NullHandler())
    return logger

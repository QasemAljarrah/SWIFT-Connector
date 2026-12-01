"""Safe, rotating diagnostics for troubleshooting without recording secrets."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_diagnostics(log_dir: Path) -> tuple[logging.Logger, Path]:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "connector-diagnostics.log"
    logger = logging.getLogger("swift_connector.diagnostics")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(getattr(handler, "baseFilename", None) == str(path.resolve()) for handler in logger.handlers):
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger, path

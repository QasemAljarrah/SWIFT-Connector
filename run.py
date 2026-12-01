#!/usr/bin/env python3
"""
Application entry point and launcher for SWIFT Screening Connector.
Loads server hosting parameters from config/app_config.json and starts Uvicorn.
"""

import sys
from pathlib import Path
import uvicorn

# Ensure the project root is in sys.path
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import APP_CONFIG_PATH, Settings


def main():
    settings = Settings.from_env()

    host = settings.app_host
    port = settings.app_port
    reload = settings.app_reload
    workers = settings.app_workers
    log_level = settings.app_log_level

    # Workers cannot be > 1 when reload is True in uvicorn
    if reload and workers > 1:
        print("[WARNING] Multiple workers are not supported with reload=True. Setting workers=1.")
        workers = 1

    config_source = "config/app_config.json" if APP_CONFIG_PATH.is_file() else "built-in defaults"

    banner = f"""
======================================================================
  SWIFT Screening Connector
======================================================================
  Server Address : http://{host}:{port}/
  Hosting Config : {config_source}
  Mode           : {"Development (Auto-reload enabled)" if reload else f"Production ({workers} workers)"}
  Log Level      : {log_level.upper()}
======================================================================
"""
    print(banner)

    # Use string import format "backend.main:app" for reload/workers support
    uvicorn.run(
        "backend.main:app",
        host=host,
        port=port,
        reload=reload,
        workers=workers if not reload else None,
        log_level=log_level,
    )


if __name__ == "__main__":
    main()

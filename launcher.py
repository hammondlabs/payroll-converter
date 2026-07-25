from __future__ import annotations

import os
from pathlib import Path
import sys

from streamlit.web import bootstrap


def _resource_path(relative_path: str) -> str:
    base_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return str(base_path / relative_path)


def main() -> None:
    app_path = _resource_path("app.py")

    os.environ.setdefault("STREAMLIT_BROWSER_GATHER_USAGE_STATS", "false")
    os.environ.setdefault("STREAMLIT_GLOBAL_DEVELOPMENT_MODE", "false")

    # Pin CORS/XSRF to Streamlit's compatible defaults so the exe ignores any
    # enableCORS=false left in the user's global config or environment, which
    # otherwise triggers a noisy "not compatible with enableXsrfProtection"
    # warning on startup. This is a local single-user app, so the defaults are
    # fine.
    flag_options = {
        "server.headless": False,
        "browser.gatherUsageStats": False,
        "global.developmentMode": False,
        "server.enableCORS": True,
        "server.enableXsrfProtection": True,
    }
    bootstrap.run(app_path, False, [], flag_options)


if __name__ == "__main__":
    main()

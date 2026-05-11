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

    flag_options = {
        "server.headless": False,
        "browser.gatherUsageStats": False,
        "global.developmentMode": False,
    }
    bootstrap.run(app_path, False, [], flag_options)


if __name__ == "__main__":
    main()

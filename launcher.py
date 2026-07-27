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

    # Pin the config the exe needs, so it ignores whatever is in the user's
    # global config.toml or STREAMLIT_* environment variables:
    #  - server.port / browser.serverPort MUST match, or the browser is opened
    #    at a port the server never binds ("localhost refused to connect").
    #  - enableCORS/enableXsrfProtection are pinned to compatible defaults to
    #    silence the startup "not compatible" warning. Local single-user app,
    #    so the defaults are correct.
    flag_options = {
        "server.headless": False,
        "browser.gatherUsageStats": False,
        "global.developmentMode": False,
        "server.port": 8501,
        "browser.serverPort": 8501,
        "server.enableCORS": True,
        "server.enableXsrfProtection": True,
    }
    # bootstrap.run() does NOT apply flag_options to the config on its own — it
    # only wires up config-file watchers with them. The `streamlit run` CLI
    # normally calls load_config_options() first; since we invoke bootstrap
    # directly, we must do it ourselves, or these overrides are silently
    # ignored and the user's environment wins.
    bootstrap.load_config_options(flag_options)
    bootstrap.run(app_path, False, [], flag_options)


if __name__ == "__main__":
    main()

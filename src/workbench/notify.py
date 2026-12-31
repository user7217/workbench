"""Tell the Workbench server that there is something new on GitHub, right after a push.

The server also looks by itself every minute or so; this only makes it sooner. So a server that is
off, asleep or out of reach is not a problem and is never reported.
"""

from __future__ import annotations

import contextlib
import urllib.request

from workbench.config import WorkbenchLocalConfig

# The server starts on it at once and the answer is not needed, so a short wait is enough
TIMEOUT_SECONDS = 1.5


def notify_server(cfg: WorkbenchLocalConfig) -> None:
    """Ask `server_url` to fetch now; does nothing when it is not set."""
    url = cfg.server_url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        return
    request = urllib.request.Request(
        f"{url}/api/sync",
        data=b"{}",
        headers={"Content-Type": "application/json", "X-Workbench": "1"},
        method="POST",
    )
    # OSError covers refused, unreachable, timed out and HTTP errors; ValueError a malformed URL
    with (
        contextlib.suppress(OSError, ValueError),
        urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS),
    ):
        pass

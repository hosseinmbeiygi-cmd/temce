from __future__ import annotations

import uvicorn

from core.config import settings


def main() -> None:
    kwargs: dict = {
        "host": settings.server_host,
        "port": settings.server_port,
        "log_level": settings.log_level.lower(),
        # Next.js's rewrite proxy reuses keep-alive sockets. uvicorn's default
        # 5s idle timeout closes them first, so the proxy sends requests down a
        # dead socket and surfaces HTTP 500 "socket hang up" ~30s later while
        # the backend eventually answers. Keep connections longer than the proxy.
        "timeout_keep_alive": 75,
    }
    if settings.is_development:
        kwargs["reload"] = True
    else:
        kwargs["workers"] = settings.workers
    uvicorn.run("apps.api.app:app", **kwargs)


if __name__ == "__main__":
    main()

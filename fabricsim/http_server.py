"""HTTP listener of a single device (its own port, next to the control server)."""

from __future__ import annotations

import contextlib

import uvicorn


class DeviceServer(uvicorn.Server):
    """Device listeners must not steal SIGINT/SIGTERM from the control server."""

    @contextlib.contextmanager
    def capture_signals(self):  # type: ignore[override]
        yield


def http_server(app, host: str, port: int, log_level: str) -> DeviceServer:
    return DeviceServer(uvicorn.Config(app, host=host, port=port, log_level=log_level, lifespan="off"))

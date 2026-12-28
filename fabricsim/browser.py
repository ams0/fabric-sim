"""Run the control API without a server: the online demo loads this in the browser (Pyodide).

``ui/src/demo/worker.ts`` calls the ASGI app through this class instead of over a network. There are
no listeners, so nothing here (or imported from here) may need ``uvicorn``, ``asyncssh`` or ``grpcio``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable
from urllib.parse import unquote

from .app import build_control_app
from .examples import example_path
from .simulator import Simulator

log = logging.getLogger("fabricsim.browser")


def _scope(kind: str, url: str) -> dict[str, Any]:
    path, _, query = url.partition("?")
    return {"type": kind, "asgi": {"version": "3.0"}, "http_version": "1.1", "path": unquote(path),
            "raw_path": path.encode(), "root_path": "", "query_string": query.encode(),
            "headers": [(b"host", b"demo"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 0), "server": ("demo", 80)}


class Channel:
    """The client side of a WebSocket to the app."""

    def __init__(self, app: Any, url: str, on_message: Callable[[str], Any], on_close: Callable[[], Any]):
        self._inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        self._on_message = on_message
        self._task = asyncio.ensure_future(self._run(app, _scope("websocket", url) | {"subprotocols": []}, on_close))

    def send(self, text: str) -> None:
        self._inbox.put_nowait({"type": "websocket.receive", "text": text})

    def close(self) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    async def _send(self, event: dict[str, Any]) -> None:
        if event["type"] == "websocket.send":
            self._on_message(event.get("text") or (event.get("bytes") or b"").decode(errors="replace"))

    async def _run(self, app: Any, scope: dict[str, Any], on_close: Callable[[], Any]) -> None:
        try:
            await app(scope, self._inbox.get, self._send)
        except Exception:  # noqa: BLE001 - the browser only needs to know that the channel ended
            log.exception("channel failed")
        finally:
            on_close()


class BrowserSim:
    def __init__(self, example: str):
        path = example_path(example)
        if path is None:
            raise ValueError(f"unknown example {example}")
        self.app = build_control_app(Simulator.from_file(path))

    async def request(self, method: str, url: str, body: str | None = None) -> tuple[int, str]:
        status, chunks = 500, []
        inbox = [{"type": "http.request", "body": (body or "").encode()}]

        async def receive() -> dict[str, Any]:
            return inbox.pop() if inbox else {"type": "http.disconnect"}

        async def send(event: dict[str, Any]) -> None:
            nonlocal status
            if event["type"] == "http.response.start":
                status = event["status"]
            else:
                chunks.append(event.get("body", b""))

        try:
            await self.app(_scope("http", url) | {"method": method, "scheme": "http"}, receive, send)
        except Exception:  # noqa: BLE001 - like a server: log it and answer 500
            log.exception("%s %s failed", method, url)
        return status, b"".join(chunks).decode()

    def connect(self, url: str, on_message: Callable[[str], Any], on_close: Callable[[], Any]) -> Channel:
        return Channel(self.app, url, on_message, on_close)

"""Browser terminal: a WebSocket connected to a device CLI.

``/sim/devices/{name}/terminal`` (WebSocket, used by the UI's xterm.js dock):

* if the device has a running SSH listener, the server opens a real SSH
  session to it (pty, ``xterm-256color``) with the device's SSH credentials and
  relays bytes both ways, so the browser gets exactly what ``ssh -p N`` gives;
* otherwise (no ``ssh_port`` or ``--no-device-ports``) it runs the same CLI
  in-process behind a small line editor.

Client -> server messages are JSON text frames::

    {"type": "input", "data": "show vlan brief\\r"}
    {"type": "resize", "cols": 120, "rows": 32}

Server -> client frames are terminal output (binary or text).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import TYPE_CHECKING, Any, Callable

from fastapi import WebSocket, WebSocketDisconnect

from .devices.gpu import EndpointDevice
from .shells import ShellExit, shell_for

if TYPE_CHECKING:
    from .runtime import Runtime

log = logging.getLogger("fabricsim.terminal")
RED, DIM, RESET = "\x1b[31m", "\x1b[2m", "\x1b[0m"


def _crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


async def _messages(ws: WebSocket):
    while True:
        try:
            raw = await ws.receive_text()
        except WebSocketDisconnect:
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            msg = {"type": "input", "data": raw}
        yield msg


async def serve_terminal(ws: WebSocket, rt: "Runtime", name: str, cols: int, rows: int) -> None:
    await ws.accept()
    dev = rt.sim.devices.get(name)
    if dev is None:
        await ws.send_text(f"{RED}unknown device {name}{RESET}\r\n")
        await ws.close()
        return
    port = rt.listening_all().get(name, {}).get("ssh")
    try:
        if port:
            await _ssh_relay(ws, rt, dev, port, cols, rows)
        else:
            await _local_shell(ws, rt, dev, cols)
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001 - report to the user, keep the server alive
        log.debug("terminal error for %s: %s", name, e)
        with contextlib.suppress(Exception):
            await ws.send_text(f"\r\n{RED}{e}{RESET}\r\n")
    with contextlib.suppress(Exception):
        await ws.close()


async def _ssh_relay(ws: WebSocket, rt: "Runtime", dev: Any, port: int, cols: int, rows: int) -> None:
    import asyncssh  # only needed with real SSH listeners; not available in the browser demo

    host = "127.0.0.1" if rt.host in ("0.0.0.0", "", "::") else rt.host
    await ws.send_text(f"{DIM}Connecting to {dev.name} (ssh -p {port} {dev.ssh_username}@{host})...{RESET}\r\n")
    try:
        conn = await asyncssh.connect(host, port, username=dev.ssh_username, password=dev.ssh_password,
                                      known_hosts=None, client_keys=None, agent_path=None)
    except asyncssh.DisconnectError as e:
        await ws.send_text(f"{RED}Connection refused: {e.reason}{RESET}\r\n")
        return
    except (OSError, asyncssh.Error) as e:
        await ws.send_text(f"{RED}Cannot connect: {e}{RESET}\r\n")
        return
    async with conn:
        proc = await conn.create_process(term_type="xterm-256color", term_size=(cols, rows), encoding=None)

        async def pump_out() -> None:
            while True:
                data = await proc.stdout.read(4096)
                if not data:
                    break
                await ws.send_bytes(data)

        async def pump_in() -> None:
            async for msg in _messages(ws):
                if msg.get("type") == "resize":
                    with contextlib.suppress(Exception):
                        proc.change_terminal_size(int(msg["cols"]), int(msg["rows"]))
                elif msg.get("type") == "input":
                    proc.stdin.write(str(msg.get("data", "")).encode())

        await _race(pump_out(), pump_in())
        await ws.send_text(f"\r\n{DIM}Connection to {dev.name} closed.{RESET}\r\n")


async def _race(*coros: Any) -> None:
    tasks = [asyncio.ensure_future(c) for c in coros]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(BaseException):
                await t


class LineEditor:
    """Minimal line discipline for the in-process fallback (echo, backspace, history, tab)."""

    def __init__(self, on_tab: Callable[[str], tuple[str, str]] | None = None) -> None:
        self.on_tab = on_tab  # typed line -> (echo text, new line)
        self.buf = ""
        self.history: list[str] = []
        self.hpos = 0
        self._esc = ""

    def feed(self, data: str) -> tuple[str, list[str | None]]:
        """Returns (echo text, completed lines). A None line means ctrl-c, '\\x04' means ctrl-d."""
        echo, lines = [], []
        for ch in data:
            if self._esc:
                self._esc += ch
                if self._esc in ("\x1b[A", "\x1b[B"):
                    if self.history:
                        self.hpos = max(0, self.hpos - 1) if self._esc == "\x1b[A" else min(len(self.history), self.hpos + 1)
                        new = self.history[self.hpos] if self.hpos < len(self.history) else ""
                        echo.append("\b \b" * len(self.buf) + new)
                        self.buf = new
                    self._esc = ""
                elif len(self._esc) >= 3 or (len(self._esc) == 2 and ch != "["):
                    self._esc = ""
                continue
            if ch == "\x1b":
                self._esc = ch
            elif ch in ("\r", "\n"):
                echo.append("\r\n")
                lines.append(self.buf)
                if self.buf.strip():
                    self.history.append(self.buf)
                self.hpos = len(self.history)
                self.buf = ""
            elif ch in ("\x7f", "\b"):
                if self.buf:
                    self.buf = self.buf[:-1]
                    echo.append("\b \b")
            elif ch == "\x03":
                echo.append("^C\r\n")
                self.buf = ""
                lines.append(None)
            elif ch == "\x04":
                if not self.buf:
                    lines.append("\x04")
            elif ch == "\x15":  # ctrl-u
                echo.append("\b \b" * len(self.buf))
                self.buf = ""
            elif ch == "\t" and self.on_tab:
                text, self.buf = self.on_tab(self.buf)
                echo.append(text)
            elif ch >= " ":
                self.buf += ch
                echo.append(ch)
        return "".join(echo), lines


async def _local_shell(ws: WebSocket, rt: "Runtime", dev: Any, cols: int) -> None:
    if isinstance(dev, EndpointDevice) and not dev.is_operational():
        await ws.send_text(f"{RED}{dev.name} is not running (powered off or installing its OS){RESET}\r\n")
        return
    shell = shell_for(lambda: rt.sim, dev, dev.ssh_username)
    await ws.send_text(f"{DIM}{dev.name} has no SSH listener; using the simulator's built-in console.{RESET}\r\n")
    await ws.send_text(_crlf(shell.banner()) + "\r\n" + _crlf(shell.prompt()))

    def on_tab(line: str) -> tuple[str, str]:
        done = shell.complete(line, len(line))
        if done is None:
            return "\a", line
        if done.choices:
            return _crlf(f"\n{shell.format_choices(done.choices, cols)}\n{shell.prompt()}{line}"), line
        return done.line[len(line):], done.line

    editor = LineEditor(on_tab)
    async for msg in _messages(ws):
        if msg.get("type") != "input":
            continue
        echo, lines = editor.feed(str(msg.get("data", "")))
        out = [echo]
        for line in lines:
            if line == "\x04":
                await ws.send_text("".join(out) + "logout\r\n")
                return
            if line is not None:
                try:
                    text, _ = shell.run(line)
                except ShellExit as e:
                    await ws.send_text("".join(out) + (_crlf(str(e)) + "\r\n" if str(e) else "") + "logout\r\n")
                    return
                if text:
                    out.append(_crlf(text.rstrip("\n")) + "\r\n")
            out.append(_crlf(shell.prompt()))
        await ws.send_text("".join(out))

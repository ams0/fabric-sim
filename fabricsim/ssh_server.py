"""Per-device SSH listeners serving the simulated CLIs (see ``shells.py``).

Every device with an ``ssh_port`` gets its own SSH server on the simulator
host ("same IP, different port")::

    ssh -p 2202 admin@127.0.0.1          # SONiC leaf (password YourPaSsWoRd)
    ssh -p 2210 root@127.0.0.1           # SRX (Juniper123)
    ssh -p 2221 ubuntu@127.0.0.1         # GPU node (ubuntu)
    ssh -p 2221 ubuntu@127.0.0.1 nvidia-smi

Interactive sessions get line editing, history and tab completion; ``ssh host <command>``
runs one command. GPU nodes refuse connections while powered off.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import asyncssh

from .devices.gpu import EndpointDevice
from .netconf import host_key
from .shells import ShellExit, shell_for

if TYPE_CHECKING:
    from .runtime import Runtime

log = logging.getLogger("fabricsim.ssh")


class _Server(asyncssh.SSHServer):
    def __init__(self, runtime: "Runtime", device_name: str):
        self.runtime, self.device_name = runtime, device_name

    def begin_auth(self, username: str) -> bool:
        dev = self.runtime.sim.devices.get(self.device_name)
        if dev is None:
            raise asyncssh.DisconnectError(asyncssh.DISC_HOST_NOT_ALLOWED_TO_CONNECT,
                                           f"{self.device_name} is no longer in the topology")
        if isinstance(dev, EndpointDevice) and not dev.is_operational():
            raise asyncssh.DisconnectError(asyncssh.DISC_HOST_NOT_ALLOWED_TO_CONNECT,
                                           f"{dev.name} is not running (powered off or installing its OS)")
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        dev = self.runtime.sim.devices.get(self.device_name)
        return dev is not None and username == dev.ssh_username and password == dev.ssh_password


async def _handle(process: asyncssh.SSHServerProcess, runtime: "Runtime", device_name: str) -> None:
    dev = runtime.sim.devices.get(device_name)
    if dev is None:
        process.exit(255)
        return
    if process.subsystem:
        process.stderr.write(f"subsystem '{process.subsystem}' not available on this port\n")
        process.exit(1)
        return
    shell = shell_for(lambda: runtime.sim, dev, process.get_extra_info("username") or dev.ssh_username)

    def out(text: str) -> None:
        if text:
            process.stdout.write(text.rstrip("\n") + "\n")

    if process.command:  # ssh host <command>
        status = 0
        try:
            for cmd in process.command.split(";"):
                text, status = shell.run(cmd)
                out(text)
        except ShellExit as e:
            if str(e):
                out(str(e))
        process.exit(status)
        return

    def on_tab(line: str, pos: int) -> tuple[str, int] | bool:
        done = shell.complete(line, pos)
        if done is None:
            return False  # rings the bell
        if done.choices:  # leave the typed line above the list; the editor redraws it after the new prompt
            choices = shell.format_choices(done.choices, process.get_terminal_size()[0])
            process.stdout.write(f"{line}\n{choices}\n{shell.prompt()}")
        return done.line, done.pos

    if process.get_terminal_type():
        process.channel.register_key("\t", on_tab)

    out(shell.banner())
    try:
        need_prompt = True
        while True:
            if need_prompt:
                process.stdout.write(shell.prompt())
            need_prompt = True
            try:
                line = await process.stdin.readline()
            except asyncssh.TerminalSizeChanged:
                need_prompt = False  # window resized mid-line: keep the current prompt/input
                continue
            except asyncssh.BreakReceived:
                continue
            if not line:  # EOF / ctrl-d
                break
            try:
                text, _ = shell.run(line)
            except ShellExit as e:
                if str(e):
                    out(str(e))
                break
            out(text)
    except (ConnectionError, asyncssh.Error) as e:
        log.debug("ssh session ended: %s", e)
    process.exit(0)


async def start_ssh(runtime: "Runtime", device_name: str, host: str, port: int) -> asyncssh.SSHAcceptor:
    return await asyncssh.create_server(
        lambda: _Server(runtime, device_name), host, port, server_host_keys=[host_key()],
        process_factory=lambda p: _handle(p, runtime, device_name), encoding="utf-8", allow_scp=False,
        line_editor=True, line_history=200, keepalive_interval=30,
    )

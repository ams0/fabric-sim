"""NETCONF over SSH (RFC 6241/6242) for simulated Juniper SRX firewalls.

Works with ncclient and Juniper PyEZ (``jnpr.junos.Device``). Supports:

* base 1.0 (``]]>]]>``) and base 1.1 (chunked) framing
* standard operations: ``get-config``, ``edit-config`` (``config-text`` with
  ``configuration-set`` / ``configuration-text``), ``lock``/``unlock``,
  ``commit``, ``validate``, ``discard-changes``, ``close-session``, ``get``
* every Junos RPC the REST API supports (``get-software-information``,
  ``load-configuration``, ``commit-configuration``, ``get-configuration`` ...),
  with replies rendered as Junos XML
* ``<command>`` for a handful of ``show`` commands

Configuration is exchanged as set commands, curly-brace text or JSON; Junos
XML configuration (``<configuration>`` elements) is not supported.
"""

from __future__ import annotations

import itertools
import json
import logging
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any

import asyncssh
from fastapi.responses import PlainTextResponse

from .devices import junos_config as jc
from .devices.srx import JunosRpcError, SrxFirewall

if TYPE_CHECKING:
    from .runtime import Runtime

log = logging.getLogger("fabricsim.netconf")

NS = "urn:ietf:params:xml:ns:netconf:base:1.0"
EOM = b"]]>]]>"
CAPABILITIES = [
    "urn:ietf:params:netconf:base:1.0",
    "urn:ietf:params:netconf:base:1.1",
    "urn:ietf:params:netconf:capability:candidate:1.0",
    "urn:ietf:params:netconf:capability:confirmed-commit:1.0",
    "urn:ietf:params:netconf:capability:validate:1.0",
    "http://xml.juniper.net/netconf/junos/1.0",
    "http://xml.juniper.net/dmi/system/1.0",
]
CLI_COMMANDS = {
    "show version": ("get-software-information", {}),
    "show interfaces terse": ("get-interface-information", {"terse": ""}),
    "show interfaces": ("get-interface-information", {}),
    "show security zones": ("get-zones-information", {}),
    "show security policies": ("get-firewall-policies", {}),
    "show route": ("get-route-information", {}),
    "show lldp neighbors": ("get-lldp-neighbors-information", {}),
    "show system commit": ("get-commit-information", {}),
    "show chassis hardware": ("get-chassis-inventory", {}),
}
_session_ids = itertools.count(1)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def jx_to_xml(parent: ET.Element, obj: dict[str, Any]) -> None:
    """Junos-JSON (``{"k": [{"data": "v"}]}``) -> XML children of ``parent``."""
    for key, val in obj.items():
        for item in val if isinstance(val, list) else [val]:
            el = ET.SubElement(parent, key)
            if isinstance(item, dict) and set(item) == {"data"}:
                if item["data"] != "":
                    el.text = str(item["data"])
            elif isinstance(item, dict):
                jx_to_xml(el, item)
            else:
                el.text = str(item)


class NetconfError(Exception):
    def __init__(self, message: str, tag: str = "operation-failed", etype: str = "protocol"):
        super().__init__(message)
        self.message, self.tag, self.etype = message, tag, etype


class NetconfSession:
    def __init__(self, runtime: "Runtime", device_name: str, user: str):
        self.runtime, self.device_name, self.user = runtime, device_name, user
        self.session_id = next(_session_ids)

    @property
    def dev(self) -> SrxFirewall:
        d = self.runtime.sim.devices.get(self.device_name)
        if not isinstance(d, SrxFirewall):
            raise NetconfError("device no longer exists", "resource-denied")
        return d

    def hello(self) -> bytes:
        caps = "".join(f"<capability>{c}</capability>" for c in CAPABILITIES)
        return (f'<?xml version="1.0" encoding="UTF-8"?><hello xmlns="{NS}"><capabilities>{caps}</capabilities>'
                f"<session-id>{self.session_id}</session-id></hello>").encode()

    # ---- RPC dispatch ----------------------------------------------------------
    def handle(self, data: bytes) -> tuple[bytes, bool]:
        """Process one RPC; returns (reply bytes, close_session)."""
        try:
            root = ET.fromstring(data)
        except ET.ParseError as e:
            return self._reply_error({}, NetconfError(f"malformed XML: {e}", "malformed-message", "rpc")), False
        if _local(root.tag) != "rpc":
            return self._reply_error(dict(root.attrib), NetconfError("expected <rpc>", "unknown-element", "rpc")), False
        attrs = dict(root.attrib)
        ops = list(root)
        if len(ops) != 1:
            return self._reply_error(attrs, NetconfError("<rpc> must contain exactly one operation")), False
        op = ops[0]
        name = _local(op.tag)
        try:
            body = self.dispatch(name, op)
        except NetconfError as e:
            return self._reply_error(attrs, e), False
        except JunosRpcError as e:
            return self._reply_error(attrs, NetconfError(e.message, "operation-failed", "application")), False
        reply = ET.Element("rpc-reply", {"xmlns": NS, "xmlns:junos": "http://xml.juniper.net/junos/23.4R1/junos",
                                         **{k: v for k, v in attrs.items() if not k.startswith("{")}})
        for child in body:
            reply.append(child)
        return ET.tostring(reply), name == "close-session"

    def _reply_error(self, attrs: dict[str, str], e: NetconfError) -> bytes:
        reply = ET.Element("rpc-reply", {"xmlns": NS, **{k: v for k, v in attrs.items() if not k.startswith("{")}})
        err = ET.SubElement(reply, "rpc-error")
        for tag, text in (("error-type", e.etype), ("error-tag", e.tag), ("error-severity", "error"),
                          ("error-message", e.message)):
            ET.SubElement(err, tag).text = text
        return ET.tostring(reply)

    def _ok(self) -> list[ET.Element]:
        return [ET.Element("ok")]

    def _junos(self, rpc: str, params: dict[str, str], body: str = "") -> Any:
        return self.dev.rpc(rpc, params, body, self.user)

    @staticmethod
    def _target(op: ET.Element, which: str) -> str:
        t = next((c for c in op if _local(c.tag) == which), None)
        if t is None or not len(t):
            raise NetconfError(f"missing <{which}>", "missing-element")
        return _local(t[0].tag)

    def dispatch(self, name: str, op: ET.Element) -> list[ET.Element]:
        if name in ("close-session", "kill-session"):
            return self._ok()
        if name == "get-config":
            src = self._target(op, "source")
            db = "committed" if src == "running" else "candidate"
            text = jc.to_set_commands(self.dev.committed if db == "committed" else self.dev.candidate)
            data = ET.Element("data")
            ET.SubElement(data, "configuration-set").text = text + "\n"
            return [data]
        if name == "get":
            data = ET.Element("data")
            jx_to_xml(data, self._junos("get-software-information", {}))
            return [data]
        if name == "edit-config":
            if self._target(op, "target") != "candidate":
                raise NetconfError("only the candidate datastore is writable", "operation-not-supported")
            default_op = next((c.text for c in op if _local(c.tag) == "default-operation"), "merge") or "merge"
            text_el = next((c for c in op if _local(c.tag) == "config-text"), None)
            if text_el is None or not len(text_el):
                raise NetconfError("use <config-text> with <configuration-set> or <configuration-text>; "
                                   "Junos XML <config> is not supported by the simulator", "operation-not-supported")
            inner = text_el[0]
            fmt = {"configuration-set": "set", "configuration-text": "text"}.get(_local(inner.tag))
            if fmt is None:
                raise NetconfError(f"unsupported {_local(inner.tag)}", "unknown-element")
            action = "set" if fmt == "set" else ("replace" if default_op == "replace" else "merge")
            self._junos("load-configuration", {"format": fmt, "action": action}, inner.text or "")
            return self._ok()
        if name in ("lock", "unlock"):
            self._junos(f"{name}-configuration", {})
            return self._ok()
        if name == "commit":
            self._junos("commit-configuration", {})
            return self._ok()
        if name == "validate":
            self._junos("commit-configuration", {"check": ""})
            return self._ok()
        if name == "discard-changes":
            self._junos("discard-changes", {})
            return self._ok()
        if name == "command":
            return self._command(op)
        return self._junos_rpc(name, op)

    def _command(self, op: ET.Element) -> list[ET.Element]:
        cmd = " ".join((op.text or "").split())
        fmt = op.attrib.get("format", "xml")
        if cmd.startswith("show configuration"):
            text = jc.to_text(self.dev.committed)
            out = ET.Element("configuration-text" if fmt != "text" else "output")
            out.text = text + "\n"
            return [out]
        words, scope = cmd.split(), {}
        for word in ("logical-system", "tenant"):  # "show security zones logical-system LSYS1"
            if word in words[:-1]:
                i = words.index(word)
                scope[word] = words[i + 1]
                del words[i:i + 2]
        cmd = " ".join(words)
        if cmd not in CLI_COMMANDS:
            raise NetconfError(f"syntax error, expecting <command>: {cmd!r} not supported by the simulator "
                               f"(have: {', '.join(sorted(CLI_COMMANDS))})", "operation-not-supported")
        rpc, params = CLI_COMMANDS[cmd]
        res = self._junos(rpc, {**params, **scope})
        if fmt == "text":
            out = ET.Element("output")
            holder = ET.Element("x")
            jx_to_xml(holder, res)
            out.text = "\n".join(f"{_local(e.tag)}: {e.text.strip()}" for e in holder.iter()
                                 if e.text and e.text.strip()) + "\n"
            return [out]
        holder = ET.Element("x")
        jx_to_xml(holder, res)
        return list(holder)

    def _junos_rpc(self, name: str, op: ET.Element) -> list[ET.Element]:
        params: dict[str, str] = dict(op.attrib)
        body = ""
        for child in op:
            tag = _local(child.tag)
            if name == "load-configuration" and tag in ("configuration-set", "configuration-text",
                                                       "configuration-json"):
                body = child.text or ""
                params["format"] = {"configuration-set": "set", "configuration-text": "text",
                                    "configuration-json": "json"}[tag]
                if params["format"] == "set":
                    params["action"] = "set"
            elif name == "load-configuration" and tag == "configuration":
                raise NetconfError("Junos XML configuration is not supported by the simulator; "
                                   "load with format='set' or format='text'", "operation-not-supported")
            elif len(child):
                params[tag] = ET.tostring(child, encoding="unicode")
            else:
                params[tag] = (child.text or "").strip()
        if name == "load-configuration" and params.get("format") == "xml":
            raise NetconfError("Junos XML configuration is not supported by the simulator; "
                               "load with format='set' or format='text'", "operation-not-supported")
        if name == "get-configuration":
            fmt = params.get("format", "xml")
            if fmt in ("xml", "") and params.get("compare") != "rollback":
                raise NetconfError("get-configuration format=xml is not supported by the simulator; "
                                   "use format='text', 'set' or 'json'", "operation-not-supported")
        res = self._junos(name, params, body)
        if isinstance(res, PlainTextResponse):
            text = res.body.decode()
            if params.get("compare") == "rollback":
                info = ET.Element("configuration-information")
                ET.SubElement(info, "configuration-output").text = text
                return [info]
            tag = {"set": "configuration-set", "text": "configuration-text"}.get(params.get("format", ""),
                                                                                    "configuration-text")
            el = ET.Element(tag)
            el.text = text
            return [el]
        if res == {"ok": True}:
            return self._ok()
        if "configuration" in res and isinstance(res["configuration"], dict):
            el = ET.Element("configuration-json")
            el.text = json.dumps(res)
            return [el]
        holder = ET.Element("x")
        jx_to_xml(holder, res)
        return list(holder)


# ---- SSH transport ---------------------------------------------------------------

class _Server(asyncssh.SSHServer):
    def __init__(self, runtime: "Runtime", device_name: str):
        self.runtime, self.device_name = runtime, device_name

    def begin_auth(self, username: str) -> bool:
        dev = self.runtime.sim.devices.get(self.device_name)
        return bool(dev is None or dev.auth_enabled)

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        dev = self.runtime.sim.devices.get(self.device_name)
        return dev is not None and username == dev.username and password == dev.password


async def _read_message(reader: asyncssh.SSHReader, buf: bytearray, chunked: bool) -> bytes | None:
    if not chunked:
        while EOM not in buf:
            data = await reader.read(65536)
            if not data:
                return None
            buf.extend(data)
        idx = buf.index(EOM)
        msg = bytes(buf[:idx])
        del buf[:idx + len(EOM)]
        return msg
    out = bytearray()
    while True:
        while b"\n" not in buf[1:] or len(buf) < 4:
            data = await reader.read(65536)
            if not data:
                return None
            buf.extend(data)
        if not buf.startswith(b"\n#"):
            raise NetconfError("bad chunk framing", "malformed-message", "transport")
        nl = buf.index(b"\n", 2)
        size_s = bytes(buf[2:nl])
        if size_s == b"#":
            del buf[:nl + 1]
            return bytes(out)
        size = int(size_s)
        while len(buf) < nl + 1 + size:
            data = await reader.read(65536)
            if not data:
                return None
            buf.extend(data)
        out.extend(buf[nl + 1:nl + 1 + size])
        del buf[:nl + 1 + size]


def _frame(msg: bytes, chunked: bool) -> bytes:
    return b"\n#%d\n%s\n##\n" % (len(msg), msg) if chunked else msg + EOM


async def _handle(process: asyncssh.SSHServerProcess, runtime: "Runtime", device_name: str) -> None:
    if process.subsystem != "netconf":
        process.stderr.write(b"only the 'netconf' subsystem is available\n")
        process.exit(1)
        return
    sess = NetconfSession(runtime, device_name, process.get_extra_info("username") or "root")
    process.stdout.write(sess.hello() + EOM)
    buf = bytearray()
    try:
        hello = await _read_message(process.stdin, buf, chunked=False)
        if hello is None:
            return
        try:
            caps = {(c.text or "").strip() for c in ET.fromstring(hello).iter() if _local(c.tag) == "capability"}
        except ET.ParseError:
            caps = set()
        chunked = "urn:ietf:params:netconf:base:1.1" in caps
        while True:
            msg = await _read_message(process.stdin, buf, chunked)
            if msg is None:
                break
            reply, close = sess.handle(msg)
            process.stdout.write(_frame(reply, chunked))
            if close:
                break
    except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, ConnectionError, NetconfError) as e:
        log.debug("netconf session ended: %s", e)
    finally:
        process.exit(0)


_HOST_KEY: asyncssh.SSHKey | None = None


def host_key() -> asyncssh.SSHKey:
    global _HOST_KEY
    if _HOST_KEY is None:
        _HOST_KEY = asyncssh.generate_private_key("ssh-ed25519")
    return _HOST_KEY


async def start_netconf(runtime: "Runtime", device_name: str, host: str, port: int) -> asyncssh.SSHAcceptor:
    return await asyncssh.create_server(
        lambda: _Server(runtime, device_name), host, port, server_host_keys=[host_key()],
        process_factory=lambda p: _handle(p, runtime, device_name), encoding=None, allow_scp=False,
        line_editor=False, keepalive_interval=30,
    )

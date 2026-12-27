"""gNMI (gRPC Network Management Interface) server for simulated SONiC switches.

Implements ``Capabilities``, ``Get``, ``Set`` and ``Subscribe`` (ONCE, POLL and
STREAM with SAMPLE / ON_CHANGE) over insecure gRPC, authenticating with the
``username`` / ``password`` metadata that SONiC's gNMI server (and pygnmi,
gnmic) use.

Paths
-----
* SONiC YANG, same models as the RESTCONF API::

    /sonic-vlan:sonic-vlan/VLAN/VLAN_LIST[name=Vlan100]/vlanid
    (origin "sonic-vlan", path /sonic-vlan/VLAN/... is accepted too)

* OpenConfig, writable: ``interfaces`` (with counters), ``network-instances``,
  ``acl`` and ``routing-policy``; read-only: ``lldp``, ``lacp``, ``mclag`` and ``system``, e.g.
  ``/openconfig-interfaces:interfaces/interface[name=Ethernet0]/state/counters``

``Set`` applies all deletes, replaces and updates of one request to a copy of
CONFIG_DB and validates/commits them together (all-or-nothing).
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import grpc

from . import gnmi as g
from .devices import openconfig
from .devices.sonic import LISTS, MODULE_TABLES, TABLE_LISTS, RestconfError, SonicSwitch

if TYPE_CHECKING:
    from .runtime import Runtime

OC_ROOTS = {
    "lldp": ("openconfig-lldp", "oc_lldp"),
    "lacp": ("openconfig-lacp", "oc_lacp"),
    "mclag": ("openconfig-mclag", "oc_mclag"),
    "system": ("openconfig-system", "oc_system"),
    **{root: (module, "oc_tree") for root, (module, _) in openconfig.MODELS.items()},
}
STATUS_FOR_TAG = {"invalid-value": grpc.StatusCode.INVALID_ARGUMENT,
                  "missing-element": grpc.StatusCode.INVALID_ARGUMENT,
                  "unknown-element": grpc.StatusCode.INVALID_ARGUMENT,
                  "malformed-message": grpc.StatusCode.INVALID_ARGUMENT,
                  "resource-denied": grpc.StatusCode.ALREADY_EXISTS,
                  "operation-not-supported": grpc.StatusCode.UNIMPLEMENTED}


class GnmiError(Exception):
    def __init__(self, code: grpc.StatusCode, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def path_to_str(p: Any) -> str:
    parts = []
    for e in p.elem:
        keys = "".join(f"[{k}={v}]" for k, v in sorted(e.key.items()))
        parts.append(f"{e.name}{keys}")
    return ("" if not p.origin else f"{p.origin}:") + "/" + "/".join(parts)


def _join(prefix: Any, path: Any) -> tuple[str, list[tuple[str, dict[str, str]]]]:
    origin = path.origin or (prefix.origin if prefix is not None else "")
    elems = []
    if prefix is not None:
        elems += [(e.name, dict(e.key)) for e in prefix.elem]
    elems += [(e.name, dict(e.key)) for e in path.elem]
    return origin, elems


def _strip(n: str) -> str:
    return n.split(":", 1)[1] if ":" in n else n


class Resolved:
    """A gNMI path resolved against one switch."""

    def __init__(self, kind: str, tgt: dict | None = None, oc_root: str | None = None,
                 oc_rest: list | None = None):
        self.kind, self.tgt, self.oc_root, self.oc_rest = kind, tgt, oc_root, oc_rest or []


def resolve(origin: str, elems: list[tuple[str, dict[str, str]]]) -> Resolved:
    if not elems:
        raise GnmiError(grpc.StatusCode.INVALID_ARGUMENT, "empty path: specify a model root, e.g. "
                        "/sonic-vlan:sonic-vlan or /openconfig-interfaces:interfaces")
    first, _ = elems[0]
    if ":" not in first and origin and origin not in ("openconfig", "rfc7951", "sonic-db"):
        first = f"{origin}:{first}"
    mod, _, cont = first.partition(":") if ":" in first else ("", "", first)
    if (mod or cont) in MODULE_TABLES and (not mod or mod == cont):
        module = mod or cont
        raw = [f"{module}:{module}"]
        for i, (name, keys) in enumerate(elems[1:], start=1):
            name = _strip(name)
            if i == 2 and name in LISTS:
                if keys:
                    vals = []
                    for k in LISTS[name]["keys"]:
                        if k not in keys:
                            raise GnmiError(grpc.StatusCode.INVALID_ARGUMENT, f"{name}: missing key {k}")
                        vals.append(quote(str(keys[k]), safe=""))
                    raw.append(f"{name}={','.join(vals)}")
                else:
                    raw.append(name)
            else:
                raw.append(name)
        try:
            return Resolved("sonic", tgt=SonicSwitch.parse_path("/".join(raw)))
        except RestconfError as e:
            raise GnmiError(grpc.StatusCode.NOT_FOUND if e.status == 404 else grpc.StatusCode.INVALID_ARGUMENT,
                            e.message) from None
    root = _strip(first)
    if root in OC_ROOTS and (not mod or mod == OC_ROOTS[root][0] or origin == "openconfig"):
        return Resolved("oc", oc_root=root, oc_rest=elems[1:])
    raise GnmiError(grpc.StatusCode.NOT_FOUND, f"unsupported path root {first!r}")


def _status(e: RestconfError, default: grpc.StatusCode = grpc.StatusCode.INVALID_ARGUMENT) -> grpc.StatusCode:
    return grpc.StatusCode.NOT_FOUND if e.status == 404 else STATUS_FOR_TAG.get(e.tag, default)


class GnmiService:
    def __init__(self, runtime: "Runtime", device_name: str):
        self.runtime, self.device_name = runtime, device_name

    @property
    def dev(self) -> SonicSwitch:
        d = self.runtime.sim.devices.get(self.device_name)
        if not isinstance(d, SonicSwitch):
            raise GnmiError(grpc.StatusCode.UNAVAILABLE, "device no longer exists")
        return d

    async def _auth(self, context: grpc.aio.ServicerContext) -> None:
        dev = self.dev
        if not dev.auth_enabled:
            return
        md = dict(context.invocation_metadata() or ())
        if md.get("username") != dev.username or md.get("password") != dev.password:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "invalid username/password metadata")

    # ---- data access ---------------------------------------------------------
    def read(self, r: Resolved) -> Any:
        dev = self.dev
        if r.kind == "oc":
            view = getattr(dev, OC_ROOTS[r.oc_root][1])
            doc = view(r.oc_root) if r.oc_root in openconfig.MODELS else view()
            top = next(iter(doc.values())) if r.oc_root != "system" else doc
            try:
                return openconfig.navigate(top, r.oc_rest)
            except RestconfError as e:
                raise GnmiError(_status(e), e.message) from None
        try:
            res = dev.get(r.tgt)
        except RestconfError as e:
            raise GnmiError(STATUS_FOR_TAG.get(e.tag, grpc.StatusCode.NOT_FOUND), e.message) from None
        val = next(iter(res.values()))
        if r.tgt["level"] == "entry":
            val = val[0]
        return val

    @staticmethod
    def typed(val: Any, encoding: int) -> Any:
        tv = g.TypedValue()
        payload = json.dumps(val).encode()
        if encoding == g.ENCODING["JSON"]:
            tv.json_val = payload
        else:
            tv.json_ietf_val = payload
        return tv

    def notification(self, paths: list[tuple[Any, Resolved]], encoding: int, prefix: Any = None) -> Any:
        n = g.Notification(timestamp=time.time_ns())
        if prefix is not None:
            n.prefix.CopyFrom(prefix)
        for p, r in paths:
            u = n.update.add()
            u.path.CopyFrom(p)
            u.val.CopyFrom(self.typed(self.read(r), encoding))
        return n

    # ---- RPCs --------------------------------------------------------------------
    async def Capabilities(self, request: Any, context: grpc.aio.ServicerContext) -> Any:
        await self._auth(context)
        resp = g.CapabilityResponse(gNMI_version=g.GNMI_VERSION)
        for m in sorted(MODULE_TABLES):
            resp.supported_models.add(name=m, organization="SONiC", version="1.0")
        for root, (mod, _) in sorted(OC_ROOTS.items()):
            resp.supported_models.add(name=mod, organization="OpenConfig working group", version="1.0")
        resp.supported_encodings.extend([g.ENCODING["JSON"], g.ENCODING["JSON_IETF"]])
        return resp

    def _check_encoding(self, enc: int) -> None:
        if enc not in (g.ENCODING["JSON"], g.ENCODING["JSON_IETF"]):
            raise GnmiError(grpc.StatusCode.UNIMPLEMENTED, "only JSON and JSON_IETF encodings are supported")

    async def Get(self, request: Any, context: grpc.aio.ServicerContext) -> Any:
        await self._auth(context)
        try:
            self._check_encoding(request.encoding)
            pfx = request.prefix if request.HasField("prefix") else None
            resp = g.GetResponse()
            for p in request.path:
                r = resolve(*_join(pfx, p))
                resp.notification.append(self.notification([(p, r)], request.encoding, pfx))
            return resp
        except GnmiError as e:
            await context.abort(e.code, e.message)

    @staticmethod
    def _value(tv: Any) -> Any:
        kind = tv.WhichOneof("value")
        if kind in ("json_ietf_val", "json_val"):
            try:
                return json.loads(getattr(tv, kind) or b"null")
            except ValueError as e:
                raise GnmiError(grpc.StatusCode.INVALID_ARGUMENT, f"{kind} is not valid JSON: {e}") from None
        if kind in ("string_val", "int_val", "uint_val", "bool_val", "float_val", "double_val"):
            return getattr(tv, kind)
        raise GnmiError(grpc.StatusCode.UNIMPLEMENTED, f"unsupported value type {kind}")

    @staticmethod
    def _wrap(tgt: dict, value: Any) -> Any:
        lvl = tgt["level"]
        if lvl in ("leaf", "entry", "list"):  # SONiC clients also send {"VLAN_LIST": [...]} on the list path
            value = openconfig.schema.unwrap(tgt["leaf"] if lvl == "leaf" else tgt["list"], value)
        if lvl == "entry" and isinstance(value, list) and len(value) == 1:
            value = value[0]
        if lvl == "leaf":
            return {tgt["leaf"]: value}
        if lvl == "entry":
            return {tgt["list"]: [value]}
        if lvl == "list":
            return {tgt["list"]: value if isinstance(value, list) else [value]}
        return value

    async def Set(self, request: Any, context: grpc.aio.ServicerContext) -> Any:
        await self._auth(context)
        dev = self.dev
        pfx = request.prefix if request.HasField("prefix") else None
        db = copy.deepcopy(dev.config_db)
        resp = g.SetResponse(timestamp=time.time_ns())
        if pfx is not None:
            resp.prefix.CopyFrom(pfx)
        try:
            ops = [(p, "DELETE", None, "DELETE") for p in request.delete] + \
                  [(u.path, "PUT", u.val, "REPLACE") for u in request.replace] + \
                  [(u.path, "PATCH", u.val, "UPDATE") for u in request.update]
            for p, method, val, opname in ops:
                r = resolve(*_join(pfx, p))
                if r.kind == "oc" and r.oc_root in openconfig.MODELS:
                    openconfig.apply_op(db, method, r.oc_root, r.oc_rest, None if val is None else self._value(val),
                                        missing_ok=True)
                    resp.response.add(op=g.UPDATE_OP[opname]).path.CopyFrom(p)
                    continue
                if r.kind != "sonic":
                    raise GnmiError(grpc.StatusCode.PERMISSION_DENIED, f"{path_to_str(p)} is read-only")
                body = None if val is None else self._wrap(r.tgt, self._value(val))
                if method == "PATCH" and r.tgt["level"] in ("module", "table") and isinstance(body, dict):
                    body = {k: v for k, v in body.items()}
                dev.apply_op(db, method, r.tgt, body)
                res = resp.response.add(op=g.UPDATE_OP[opname])
                res.path.CopyFrom(p)
            dev.commit(db)
            return resp
        except RestconfError as e:
            await context.abort(_status(e), e.message)
        except GnmiError as e:
            await context.abort(e.code, e.message)

    async def Subscribe(self, request_iterator: Any, context: grpc.aio.ServicerContext):
        await self._auth(context)
        it = request_iterator.__aiter__()
        try:
            first = await it.__anext__()
        except StopAsyncIteration:
            return
        if not first.HasField("subscribe"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "first SubscribeRequest must carry 'subscribe'")
        sl = first.subscribe
        try:
            self._check_encoding(sl.encoding)
            pfx = sl.prefix if sl.HasField("prefix") else None
            subs = [(s, resolve(*_join(pfx, s.path))) for s in sl.subscription]
            if not subs:
                raise GnmiError(grpc.StatusCode.INVALID_ARGUMENT, "no subscriptions")
        except GnmiError as e:
            await context.abort(e.code, e.message)
            return

        def snapshot(items: list) -> Any:
            return self.notification([(s.path, r) for s, r in items], sl.encoding, pfx)

        def sync() -> Any:
            return g.SubscribeResponse(sync_response=True)

        try:
            if not sl.updates_only:
                yield g.SubscribeResponse(update=snapshot(subs))
            yield sync()
            if sl.mode == g.SUB_LIST_MODE["ONCE"]:
                return
            if sl.mode == g.SUB_LIST_MODE["POLL"]:
                async for req in it:
                    if req.HasField("poll"):
                        yield g.SubscribeResponse(update=snapshot(subs))
                        yield sync()
                return
            # STREAM
            now = time.monotonic()
            state = []
            for s, r in subs:
                sample = s.mode == g.SUB_MODE["SAMPLE"]
                interval = max(s.sample_interval / 1e9, 0.1) if s.sample_interval else (10.0 if sample else 1.0)
                last = json.dumps(self.read(r), sort_keys=True)
                state.append({"s": s, "r": r, "sample": sample, "interval": interval, "next": now + interval,
                              "last": last})
            while not context.done():
                now = time.monotonic()
                due = []
                for st in state:
                    if now < st["next"]:
                        continue
                    st["next"] = now + st["interval"]
                    if st["sample"]:
                        due.append((st["s"], st["r"]))
                    else:
                        cur = json.dumps(self.read(st["r"]), sort_keys=True)
                        if cur != st["last"]:
                            st["last"] = cur
                            due.append((st["s"], st["r"]))
                if due:
                    yield g.SubscribeResponse(update=snapshot(due))
                await asyncio.sleep(max(0.05, min(st["next"] for st in state) - time.monotonic()))
        except GnmiError as e:
            await context.abort(e.code, e.message)


def _ser(m: Any) -> bytes:
    return m.SerializeToString()


async def start_gnmi(runtime: "Runtime", device_name: str, host: str, port: int) -> grpc.aio.Server:
    svc = GnmiService(runtime, device_name)
    handlers = {
        "Capabilities": grpc.unary_unary_rpc_method_handler(svc.Capabilities, g.CapabilityRequest.FromString, _ser),
        "Get": grpc.unary_unary_rpc_method_handler(svc.Get, g.GetRequest.FromString, _ser),
        "Set": grpc.unary_unary_rpc_method_handler(svc.Set, g.SetRequest.FromString, _ser),
        "Subscribe": grpc.stream_stream_rpc_method_handler(svc.Subscribe, g.SubscribeRequest.FromString, _ser),
    }
    server = grpc.aio.server()
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler("gnmi.gNMI", handlers),))
    if server.add_insecure_port(f"{host}:{port}") == 0:
        raise OSError(f"cannot bind gNMI port {host}:{port}")
    await server.start()
    return server

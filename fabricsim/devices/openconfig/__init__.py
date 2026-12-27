"""Writable OpenConfig models of a SONiC switch, translated to and from CONFIG_DB.

``MODELS`` maps the top container to its YANG module and tree. RESTCONF and gNMI both go through
``apply_op`` / ``config_tree``; validation and commit stay with ``SonicSwitch.commit``.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from . import schema
from .acl import ACL
from .interfaces import INTERFACES
from .network_instances import NETWORK_INSTANCES
from .routing_policy import ROUTING_POLICY
from .schema import Box, Lst, PathElem, bad, strip

MODELS: dict[str, tuple[str, Box]] = {
    "interfaces": ("openconfig-interfaces", INTERFACES),
    "network-instances": ("openconfig-network-instance", NETWORK_INSTANCES),
    "acl": ("openconfig-acl", ACL),
    "routing-policy": ("openconfig-routing-policy", ROUTING_POLICY),
}


def config_tree(db: dict, root: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """The whole model as ``{"module:container": ...}``, with operational ``state`` merged in."""
    module, tree = MODELS[root]
    config = schema.read(tree, db, {})
    return {f"{module}:{root}": schema.merge(tree, config, state) if state else config}


def apply_op(db: dict, method: str, root: str, elems: list[PathElem], body: Any, missing_ok: bool = False) -> int:
    """Apply one PUT / PATCH / POST / DELETE to ``db`` in place; returns the RESTCONF status code."""
    target = schema.locate(MODELS[root][1], elems, f"/{root}")
    there = schema.exists(target, db)
    if method == "DELETE":
        if there:
            schema.erase(target.node, db, target.k, target.entry)
        elif not missing_ok:
            raise bad(f"{target.path}: resource not found", status=404)
        return 204
    last = elems[-1][0] if elems else root
    if method == "POST":
        _refuse_existing(target, db, body)
    else:
        body = schema.unwrap(last, body)
    schema.put(target, db, body, method == "PUT")
    return 204 if there and method != "POST" else 201


def _refuse_existing(target: schema.Target, db: dict, body: Any) -> None:
    """POST creates child resources: list entries that already exist are a conflict."""
    if not all(schema.entry_exists(lst, db, k) for lst, k, _ in target.parents):
        raise bad(f"{target.path}: resource not found", status=404)
    box = target.node.entry if isinstance(target.node, Lst) else target.node
    if not isinstance(body, dict) or not isinstance(box, Box) or (isinstance(target.node, Lst) and not target.entry):
        raise bad(f"{target.path}: POST needs an object with the child to create", "malformed-message")
    for name, value in body.items():
        child = box.children.get(strip(name))
        if not isinstance(child, Lst):
            continue
        for item in value if isinstance(value, list) else [value]:
            keys = {strip(n): v for n, v in item.items()} if isinstance(item, dict) else {}
            path = [(strip(name), {n: str(keys[n]) for n in child.keys if n in keys})]
            sub = schema.locate(Box({strip(name): child}), path, target.path) if path[0][1] else None
            if sub and schema.exists(schema.Target(child, {**target.k, **sub.k}, sub.path, entry=True, parents=[
                    (child, {**target.k, **sub.k}, sub.path)]), db):
                raise bad(f"{sub.path} already exists", "resource-denied", 409)


def parse_restconf(raw: str) -> tuple[str, list[PathElem]] | None:
    """``openconfig-interfaces:interfaces/interface=Ethernet0/config`` -> (root, path); None for other modules."""
    segs = [s for s in raw.split("/") if s]
    module, _, root = unquote(segs[0]).partition(":") if segs else ("", "", "")
    if root not in MODELS or MODELS[root][0] != module:
        return None
    elems: list[PathElem] = []
    node: Any = MODELS[root][1]
    for seg in segs[1:]:
        name, sep, keys = seg.partition("=")
        name = strip(unquote(name))
        box = node.entry if isinstance(node, Lst) else node
        node = box.children.get(name) if isinstance(box, Box) else None
        values = [unquote(v) for v in keys.split(",")] if sep else []
        if sep and (not isinstance(node, Lst) or len(values) != len(node.keys)):
            raise bad(f"{name}: expected keys {', '.join(node.keys)}" if isinstance(node, Lst) else f"{name} is not a list")
        elems.append((name, dict(zip(node.keys, values)) if isinstance(node, Lst) else {}))
    return root, elems


def navigate(doc: Any, elems: list[PathElem]) -> Any:
    """The part of a tree at ``elems``; raises a 404 error when it is not there."""
    for name, keys in elems:
        match = next((n for n in doc if strip(n) == strip(name)), None) if isinstance(doc, dict) else None
        if match is None:
            raise bad(f"{strip(name)} not found", status=404)
        doc = doc[match]
        if keys:
            if not isinstance(doc, list):
                raise bad(f"{strip(name)} is not a list")
            doc = next((e for e in doc if all(strip(e.get(n)) == strip(v) for n, v in keys.items())), None)
            if doc is None:
                raise bad(f"{strip(name)}{keys} not found", status=404)
    return doc

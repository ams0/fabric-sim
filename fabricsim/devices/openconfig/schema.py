"""Bind OpenConfig trees to CONFIG_DB.

A model is a tree of ``Box`` (container), ``Lst`` (list) and ``Leaf`` nodes. Leaves and lists know
which CONFIG_DB rows they stand for, so one definition serves reads, updates, replaces and deletes,
and nothing is stored outside CONFIG_DB. Callbacks receive ``db`` and ``k``, the list keys collected on
the way down (``{"if": "Ethernet0", "sub": "0"}``).

Elements that are not in a model are rejected with an explanation rather than ignored: a
controller must be able to trust that what was accepted has an effect.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Union

from ...policy import as_list, is_number
from ..errors import RestconfError

Keys = dict[str, str]
PathElem = tuple[str, dict[str, str]]


MODULE_PREFIX = re.compile(r"^[A-Za-z]\w*(-\w+)+:")  # hyphenated, so IPv6 addresses and communities are left alone


def strip(name: Any) -> str:
    """Drop a YANG module prefix: ``openconfig-policy-types:BGP`` -> ``BGP``."""
    return MODULE_PREFIX.sub("", str(name))


def bad(message: str, tag: str = "invalid-value", status: int = 400) -> RestconfError:
    return RestconfError(status, tag, message)


@dataclass
class Leaf:
    get: Callable[[dict, Keys], Any]
    set: Callable[[dict, Keys, Any], None]
    clear: Callable[[dict, Keys], None] = lambda db, k: None


@dataclass
class Box:
    children: dict[str, "Node"]
    when: Callable[[Keys], bool] = lambda k: True  # does this container apply to these list keys?


@dataclass
class Lst:
    keys: tuple[str, ...]                                   # YANG key leaves
    bind: tuple[str, ...]                                   # their names in ``k``
    entry: Box
    rows: Callable[[dict, Keys], Iterable[tuple]]           # key values of the existing entries
    create: Callable[[dict, Keys], None] = lambda db, k: None
    delete: Callable[[dict, Keys], None] = lambda db, k: None
    check: Callable[[dict, Keys], None] = lambda db, k: None  # runs once an entry has been written
    norm: Callable[[str], str] = strip                      # canonical form of a key value


Node = Union[Leaf, Box, Lst]


# ---- leaf helpers ----------------------------------------------------------------

def to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if str(v).lower() in ("true", "false"):
        return str(v).lower() == "true"
    raise ValueError(f"expected true or false, got {v!r}")


def to_uint(v: Any) -> int:
    n = int(v)
    if isinstance(v, bool) or not 0 <= n <= 0xFFFFFFFF:
        raise ValueError(f"expected a number, got {str(v)[:20]!r}")
    return n


def _number_or_raw(v: Any) -> Any:
    return int(v) if is_number(v) else v  # sonic-* writes are not type checked


def field_leaf(table: Union[str, Callable[[Keys], str]], row: str, fld: str, enc: Callable[[Any], Any] = str,
               dec: Callable[[Any], Any] = lambda v: v, default: Any = None) -> Leaf:
    """A leaf stored as one field of a CONFIG_DB row; ``row`` is a format string over ``k``."""
    def tbl(k: Keys) -> str:
        return table(k) if callable(table) else table

    def get(db: dict, k: Keys) -> Any:
        v = db.get(tbl(k), {}).get(row.format(**k), {}).get(fld)
        return default if v is None else dec(v)

    def put(db: dict, k: Keys, v: Any) -> None:
        db.setdefault(tbl(k), {}).setdefault(row.format(**k), {})[fld] = enc(v)

    def clear(db: dict, k: Keys) -> None:
        db.get(tbl(k), {}).get(row.format(**k), {}).pop(fld, None)

    return Leaf(get, put, clear)


def bool_leaf(table: Any, row: str, fld: str, yes: str = "true", no: str = "false", default: Any = None) -> Leaf:
    return field_leaf(table, row, fld, lambda v: yes if to_bool(v) else no, lambda v: str(v) == yes, default)


def int_leaf(table: Any, row: str, fld: str) -> Leaf:
    return field_leaf(table, row, fld, lambda v: str(to_uint(v)), _number_or_raw)


def enum_leaf(table: Any, row: str, fld: str, values: dict[str, str]) -> Leaf:
    """OpenConfig identity / enum <-> CONFIG_DB value; the first name listed for a value is the one read back."""
    back: dict[str, str] = {}
    for oc, raw in values.items():
        back.setdefault(raw.lower(), oc)

    def enc(v: Any) -> str:
        if strip(v) not in values:
            raise ValueError(f"{strip(v)} is not supported (use {', '.join(values)})")
        return values[strip(v)]

    return field_leaf(table, row, fld, enc, lambda v: back.get(str(v).lower(), v))


def list_leaf(table: Any, row: str, fld: str, conv: Callable[[Any], str] = str) -> Leaf:
    """A leaf-list: updates add values, a replace starts from empty."""
    base = field_leaf(table, row, fld, lambda v: v, as_list)

    def put(db: dict, k: Keys, v: Any) -> None:
        new = [conv(x) for x in (v if isinstance(v, list) else [v])]
        base.set(db, k, list(dict.fromkeys((base.get(db, k) or []) + new)))

    return Leaf(base.get, put, base.clear)


def key_leaf(name: str, conv: Callable[[str], Any] = str, norm: Callable[[str], str] = strip) -> Leaf:
    """The copy of a list key under ``config``: it must agree with the key."""
    def put(db: dict, k: Keys, v: Any) -> None:
        if norm(str(v)) != k[name]:
            raise ValueError(f"{v!r} does not match the list key {k[name]!r}")

    return Leaf(lambda db, k: conv(k[name]), put)


def const_leaf(value: Callable[[Keys], Any], *also: Any) -> Leaf:
    """A leaf the simulator derives: only that value (or one of ``also``) can be written."""
    def put(db: dict, k: Keys, v: Any) -> None:
        got = strip(v) if isinstance(v, str) else v
        if got != strip(value(k)) and got != value(k) and got not in also:
            raise ValueError(f"{v!r} is not supported here (it is {value(k)!r})")

    return Leaf(lambda db, k: value(k), put)


def accept_leaf(*values: str) -> Leaf:
    """A leaf whose only supported values follow from the rest of the configuration, so nothing is stored."""
    def put(db: dict, k: Keys, v: Any) -> None:
        if strip(v) not in values:
            raise ValueError(f"{v!r} is not supported here (use {' or '.join(values)})")

    return Leaf(lambda db, k: None, put)


def row_keys(db: dict, table: str, prefix: str, arity: int) -> list[list[str]]:
    """Trailing key parts of ``table`` rows that start with ``prefix`` (``"default|"``) and have ``arity`` parts."""
    return [k[len(prefix):].split("|") for k in db.get(table, {})
            if k.startswith(prefix) and len(k.split("|")) == arity]


# ---- operations ------------------------------------------------------------------

@dataclass
class Target:
    node: Node
    k: Keys
    path: str
    parents: list[tuple[Lst, Keys, str]] = field(default_factory=list)  # list entries passed on the way
    entry: bool = False  # ``node`` is a Lst and the path selected one entry


def _entry_keys(lst: Lst, k: Keys, given: dict[str, Any], path: str) -> Keys:
    missing = [n for n in lst.keys if given.get(n) is None]
    if missing:
        raise bad(f"{path}: missing key leaf {', '.join(missing)}", "missing-element")
    out = {b: lst.norm(str(given[n])) for n, b in zip(lst.keys, lst.bind)}
    if any("|" in v for v in out.values()):  # the CONFIG_DB key separator: it would address another row
        raise bad(f"{path}: '|' is not allowed in a list key")
    return {**k, **out}


def entry_exists(lst: Lst, db: dict, k: Keys) -> bool:
    want = tuple(k[b] for b in lst.bind)
    return any(tuple(lst.norm(str(x)) for x in row) == want for row in lst.rows(db, k))


def locate(root: Box, elems: list[PathElem], path: str) -> Target:
    t = Target(root, {}, path)
    for name, keys in elems:
        name = strip(name)
        node = t.node.entry if isinstance(t.node, Lst) else t.node
        if isinstance(t.node, Lst) and not t.entry:
            raise bad(f"{t.path}: list keys {', '.join(t.node.keys)} are required")
        child = node.children.get(name) if isinstance(node, Box) else None
        if child is None or (isinstance(child, Box) and not child.when(t.k)):
            raise _unknown(t.path, name)
        t = Target(child, t.k, f"{t.path}/{name}", t.parents)
        if keys:
            if not isinstance(child, Lst):
                raise bad(f"{t.path} is not a list")
            k = _entry_keys(child, t.k, keys, t.path)
            t = Target(child, k, f"{t.path}[{','.join(k[b] for b in child.bind)}]",
                       t.parents + [(child, k, t.path)], True)
    return t


def _unknown(path: str, name: str) -> RestconfError:
    if name == "state":
        return bad(f"{path}/state is read-only", "operation-not-supported", 405)
    return bad(f"{path}: {name} is not modelled by the simulator, so it cannot be configured",
               "operation-not-supported", 405)


def exists(t: Target, db: dict) -> bool:
    if not all(entry_exists(lst, db, k) for lst, k, _ in t.parents):
        return False
    return t.entry or read(t.node, db, t.k) not in (None, {}, [])


def read(node: Node, db: dict, k: Keys, entry: bool = False) -> Any:
    if isinstance(node, Leaf):
        return node.get(db, k)
    if isinstance(node, Lst) and not entry:
        out = []
        for row in node.rows(db, k):
            sub = {**k, **{b: node.norm(str(v)) for b, v in zip(node.bind, row)}}
            out.append({**dict(zip(node.keys, row)), **read(node.entry, db, sub)})
        return out
    box = node.entry if isinstance(node, Lst) else node
    if not box.when(k):
        return {}
    values = {name: read(child, db, k) for name, child in box.children.items()}
    return {name: v for name, v in values.items() if v not in (None, {}, [])}


def write(node: Node, db: dict, k: Keys, body: Any, path: str, entry: bool = False) -> None:
    """Merge ``body`` (the content of ``node``) into ``db``."""
    if isinstance(node, Leaf):
        try:
            node.set(db, k, body)
        except (TypeError, ValueError, OverflowError) as e:
            raise bad(f"{path}: {e}") from None
        return
    if isinstance(node, Lst) and not entry:
        for item in body if isinstance(body, list) else [body]:
            _write_entry(node, db, k, item, path)
        return
    if body is None:
        return
    if not isinstance(body, dict):
        raise bad(f"{path}: expected an object", "malformed-message")
    box = node.entry if isinstance(node, Lst) else node
    given = {strip(name): v for name, v in body.items()}
    for name in given:
        child = box.children.get(name)
        if child is None or (isinstance(child, Box) and not child.when(k)):
            raise _unknown(path, name)
    for name, child in box.children.items():  # schema order: what others depend on comes first
        if name in given:
            write(child, db, k, given[name], f"{path}/{name}")


def _write_entry(lst: Lst, db: dict, k: Keys, item: Any, path: str) -> None:
    if not isinstance(item, dict):
        raise bad(f"{path}: expected list entries", "malformed-message")
    item = {strip(n): v for n, v in item.items()}
    config = item.get("config") or {}
    if not isinstance(config, dict):
        raise bad(f"{path}: config: expected an object", "malformed-message")
    config = {strip(n): v for n, v in config.items()}
    sub = _entry_keys(lst, k, {n: item.get(n, config.get(n)) for n in lst.keys}, path)
    where = f"{path}[{','.join(sub[b] for b in lst.bind)}]"
    _create(lst, db, sub, where)
    write(lst.entry, db, sub, {n: v for n, v in item.items() if n not in lst.keys}, where)
    lst.check(db, sub)


def _create(lst: Lst, db: dict, k: Keys, path: str) -> None:
    try:
        lst.create(db, k)
    except ValueError as e:
        raise bad(f"{path}: {e}") from None


def erase(node: Node, db: dict, k: Keys, entry: bool = False) -> None:
    if isinstance(node, Leaf):
        node.clear(db, k)
    elif isinstance(node, Lst) and not entry:
        for row in list(node.rows(db, k)):
            erase(node, db, {**k, **{b: node.norm(str(v)) for b, v in zip(node.bind, row)}}, True)
    else:
        box = node.entry if isinstance(node, Lst) else node
        if box.when(k):
            for child in reversed(list(box.children.values())):
                erase(child, db, k)
        if isinstance(node, Lst):
            node.delete(db, k)


def unwrap(last: str, body: Any) -> Any:
    """Accept a node's content both bare and wrapped in its own name (``{"config": {...}}``), as SONiC does."""
    if isinstance(body, dict) and len(body) == 1:
        (name, value), = body.items()
        if strip(name) == strip(last):
            return value
    return body


def put(t: Target, db: dict, body: Any, is_replace: bool) -> None:
    """Update or replace the target; missing list entries on the way are created."""
    if is_replace and exists(t, db):
        erase(t.node, db, t.k, t.entry)
    for lst, k, path in t.parents:
        _create(lst, db, k, path)
    if t.entry:
        assert isinstance(t.node, Lst)
        if isinstance(body, list):
            if len(body) != 1:
                raise bad(f"{t.path}: expected exactly one entry", "malformed-message")
            body = body[0]
        elif body is None:
            body = {}
        if not isinstance(body, dict):
            raise bad(f"{t.path}: expected an object", "malformed-message")
        body = {strip(n): v for n, v in body.items()}
        for name, b in zip(t.node.keys, t.node.bind):
            if name in body and t.node.norm(str(body.pop(name))) != t.k[b]:
                raise bad(f"{t.path}: key {name} in the body does not match the path")
    write(t.node, db, t.k, body, t.path, t.entry)
    for lst, k, _ in t.parents:
        lst.check(db, k)


def merge(node: Node, config: Any, state: Any) -> Any:
    """Overlay operational state (which may use prefixed names) on a config tree."""
    if isinstance(state, dict) and isinstance(config, dict):
        out = dict(config)
        box = node.entry if isinstance(node, Lst) else node
        children = box.children if isinstance(box, Box) else {}
        for name, v in state.items():
            bare = strip(name)
            mine = out.pop(bare, None)
            out[name] = v if mine is None else merge(children.get(bare, node), mine, v)
        return out
    if isinstance(state, list) and isinstance(config, list) and isinstance(node, Lst):
        def ident(e: dict) -> tuple:
            return tuple(node.norm(str(e.get(n))) for n in node.keys)
        extra = {ident(e): e for e in state}
        merged = [merge(node, e, extra.pop(ident(e), {})) for e in config]
        return merged + list(extra.values())
    return state

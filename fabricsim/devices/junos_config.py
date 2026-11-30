"""Schema-light Junos configuration tree.

The configuration is a nested ``dict`` where every ``set`` statement token is
a key, e.g. ``set interfaces xe-0/0/0 unit 100 vlan-id 100`` becomes::

    {"interfaces": {"xe-0/0/0": {"unit": {"100": {"vlan-id": {"100": {}}}}}}}

This makes ``set``/``delete`` round-trips exact without a full Junos schema.
A small table of single-valued leaves keeps ``set ... vlan-id 200`` replacing
an earlier value, as Junos does.
"""

from __future__ import annotations

import copy
import shlex
from typing import Any, Iterator

Tree = dict[str, Any]

# Leaves that hold exactly one value (setting them replaces the old value).
SINGLE_VALUE = {
    "vlan-id", "native-vlan-id", "description", "host-name", "domain-name", "time-zone",
    "protocol", "destination-port", "source-port", "mtu", "encapsulation", "instance-type",
    "route-distinguisher", "vrf-target", "inactivity-timeout", "encrypted-password", "class",
    "uid", "preference", "metric", "next-table", "router-id", "autonomous-system", "peer-as",
    "local-address", "type", "pool", "redundancy-group", "family-type",
}
# Mutually exclusive children under a given parent keyword.
EXCLUSIVE = {"then": {"permit", "deny", "reject"}}


class JunosSyntaxError(ValueError):
    pass


def tokenize(line: str) -> list[str]:
    try:
        return shlex.split(line, comments=False, posix=True)
    except ValueError as e:
        raise JunosSyntaxError(f"syntax error: {e}: {line}") from None


def expand_brackets(tokens: list[str]) -> list[list[str]]:
    if "[" not in tokens:
        return [tokens]
    i = tokens.index("[")
    try:
        j = tokens.index("]", i)
    except ValueError:
        raise JunosSyntaxError("unbalanced '['") from None
    prefix, items, suffix = tokens[:i], tokens[i + 1:j], tokens[j + 1:]
    out = []
    for item in items:
        out.extend(expand_brackets(prefix + [item] + suffix))
    return out


def set_path(tree: Tree, path: list[str]) -> None:
    if not path:
        raise JunosSyntaxError("missing statement")
    node = tree
    for idx, tok in enumerate(path):
        parent_kw = path[idx - 1] if idx > 0 else None
        if parent_kw in SINGLE_VALUE and tok not in node:
            node.clear()
        if parent_kw in EXCLUSIVE and tok in EXCLUSIVE[parent_kw]:
            for other in EXCLUSIVE[parent_kw] - {tok}:
                node.pop(other, None)
        node = node.setdefault(tok, {})


def delete_path(tree: Tree, path: list[str]) -> bool:
    if not path:
        tree.clear()
        return True
    chain = [tree]
    node = tree
    for tok in path[:-1]:
        if tok not in node:
            return False
        node = node[tok]
        chain.append(node)
    if path[-1] not in node:
        return False
    del node[path[-1]]
    # prune containers left empty by the delete
    for i in range(len(path) - 1, 0, -1):
        if chain[i]:
            break
        del chain[i - 1][path[i - 1]]
    return True


def apply_set_commands(tree: Tree, text: str) -> list[str]:
    """Apply set/delete statements to ``tree`` in place. Returns warnings."""
    warnings: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = tokenize(line)
        verb, rest = tokens[0], tokens[1:]
        if verb == "set":
            for p in expand_brackets(rest):
                set_path(tree, p)
        elif verb == "delete":
            for p in expand_brackets(rest):
                if not delete_path(tree, p):
                    warnings.append(f"line {lineno}: statement not found: {' '.join(p)}")
        else:
            raise JunosSyntaxError(f"line {lineno}: unsupported command '{verb}' (only set/delete)")
    return warnings


def iter_leaf_paths(tree: Tree, prefix: list[str] | None = None) -> Iterator[list[str]]:
    prefix = prefix or []
    for k, v in tree.items():
        if v:
            yield from iter_leaf_paths(v, prefix + [k])
        else:
            yield prefix + [k]


def _quote(tok: str) -> str:
    return f'"{tok}"' if (not tok or any(c in tok for c in ' "\';{}[]#')) else tok


def to_set_commands(tree: Tree) -> str:
    return "\n".join("set " + " ".join(_quote(t) for t in p) for p in iter_leaf_paths(tree))


def to_text(tree: Tree, indent: int = 0) -> str:
    """Render in Junos curly-brace style (approximate, for display)."""
    lines = []
    pad = "    " * indent
    for k, v in tree.items():
        # collapse single-child chains into one line: "unit 100 {", "vlan-id 100;"
        words = [_quote(k)]
        node = v
        while len(node) == 1 and not next(iter(node.values())):
            (only,) = node
            words.append(_quote(only))
            node = {}
            break
        if node:
            lines.append(f"{pad}{' '.join(words)} {{")
            lines.append(to_text(node, indent + 1))
            lines.append(f"{pad}}}")
        else:
            lines.append(f"{pad}{' '.join(words)};")
    return "\n".join(line for line in lines if line)


def deep_merge(dst: Tree, src: Tree) -> None:
    for k, v in src.items():
        if not isinstance(v, dict):
            raise JunosSyntaxError(f"invalid JSON configuration value at {k!r}: expected object")
        if k in dst:
            deep_merge(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)


# ---- read helpers ----------------------------------------------------------

def node(tree: Tree, *path: str) -> Tree:
    """Return the subtree at ``path`` (empty dict if absent)."""
    n = tree
    for p in path:
        n = n.get(p)
        if n is None:
            return {}
    return n


def has(tree: Tree, *path: str) -> bool:
    n = tree
    for p in path:
        if p not in n:
            return False
        n = n[p]
    return True


def value(tree: Tree, *path: str) -> str | None:
    """Return the single value under ``path`` (e.g. vlan-id), or None."""
    n = node(tree, *path)
    return next(iter(n)) if n else None


def values(tree: Tree, *path: str) -> list[str]:
    return list(node(tree, *path))

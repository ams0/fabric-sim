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
    "local-address", "type", "pool", "redundancy-group", "family-type", "peer-unit", "maximum", "reserved",
}
# The same words name a list when they directly follow one of these parents.
LIST_UNDER = {"pool": {"source", "destination"}, "class": {"login"}}
# Lists whose order decides which entry matches first.
ORDERED_LISTS = {"policy", "rule"}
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


def _is_single_value(path: list[str], idx: int) -> bool:
    """Whether the statement at ``path[idx]`` holds exactly one value."""
    word = path[idx]
    return word in SINGLE_VALUE and not (idx > 0 and path[idx - 1] in LIST_UNDER.get(word, ()))


def set_path(tree: Tree, path: list[str]) -> None:
    if not path:
        raise JunosSyntaxError("missing statement")
    node = tree
    for idx, tok in enumerate(path):
        parent_kw = path[idx - 1] if idx > 0 else None
        if idx > 0 and _is_single_value(path, idx - 1) and tok not in node:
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


def same(a: Tree, b: Tree, ordered: bool = False) -> bool:
    """Equality that also notices reordered policies and rules, which plain dict equality ignores."""
    if a.keys() != b.keys() or (ordered and list(a) != list(b)):
        return False
    return all(same(v, b[k], k in ORDERED_LISTS) for k, v in a.items())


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


# ---- curly-brace ("text") format -------------------------------------------

def _curly_tokens(text: str) -> list[str]:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == "#" and (i == 0 or text[i - 1] in "\n\r\t ;{}"):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif c in "{};[]":
            out.append(c)
            i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(text[j])
                j += 1
            out.append("".join(buf))
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in '{};[]"':
                j += 1
            out.append(text[i:j])
            i = j
    return out


def text_to_paths(text: str) -> list[list[str]]:
    """Parse Junos curly-brace configuration into set-style paths."""
    return parse_text(text)[0]


def parse_text(text: str) -> tuple[list[list[str]], list[list[str]]]:
    """Parse curly-brace config -> (set paths, subtrees tagged ``replace:``)."""
    paths: list[list[str]] = []
    replaces: list[list[str]] = []
    stack: list[list[str]] = [[]]
    words: list[str] = []
    for tok in _curly_tokens(text):
        if tok == "{":
            prefix = stack[-1] + [w for w in words if not w.endswith(":")]
            if "replace:" in words:
                replaces.append(prefix)
            stack.append(prefix)
            words = []
        elif tok == "}":
            if len(stack) == 1:
                raise JunosSyntaxError("unbalanced '}'")
            if words:
                raise JunosSyntaxError(f"missing ';' after {' '.join(words)}")
            stack.pop()
        elif tok == ";":
            stmt = [w for w in words if not w.endswith(":")]  # drop inactive:/replace:/protect: tags
            if stmt:
                if "replace:" in words:
                    replaces.append(stack[-1] + stmt[:1])
                paths.extend(expand_brackets(stack[-1] + stmt))
            words = []
        else:
            words.append(tok)
    if len(stack) != 1 or words:
        raise JunosSyntaxError("unexpected end of configuration (missing '}' or ';')")
    return paths, replaces

"""Reading WoW SavedVariables files (WTF/Account/<account>/SavedVariables/*.lua).

The game writes each file as plain Lua assignments of the addon's globals:

    NaowhForeverDB = {
    ["account"] = {
    ["ahPrices"] = { ... },
    },
    "value", -- [1]
    }

`read_text` loads a file; `globals_in` finds each global's value; `value_at`
parses one value; `find` walks a path of keys and parses only the value at the
end of it, skipping every other subtree without building it. A whole
NaowhForever.lua (3.3 MB) is too slow to build in full for every call; a path
read builds only the tables a caller needs.

Tables become dicts (array items keyed 1, 2, ...). Strings become str: the
file is read as UTF-8 with surrogateescape, and `\\ddd` escapes are bytes, so
`as_bytes(s)` gives back the exact bytes a string holds (binary data such as
CBOR that addons store in strings).

Supported: what the game's writer emits (double-quoted strings with escapes,
numbers, true/false/nil, nested tables, `-- [n]` comments), plus long
strings `[[...]]` and bare-name keys. Not supported: expressions, function
calls, single-quoted strings.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Iterator

ENCODING = "utf-8"
ERRORS = "surrogateescape"


class SavedVarsError(ValueError):
    """The text is not a SavedVariables file this reader understands."""


_WS = r"(?:\s|--[^\n]*)*"
_TOKEN = re.compile(_WS + r"""(?:
    (?P<s>"(?:[^"\\]|\\.)*")
  | (?P<n>-?(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?))
  | (?P<p>[{}=,;]|\[(?!=*\[))
  | (?P<l>\[(?P<eq>=*)\[.*?\](?P=eq)\])
  | (?P<w>-?[A-Za-z_]\w*(?:\([a-z]*\))?)
  | (?P<e>\]|\Z)
)""", re.S | re.X)
_SKIP = re.compile(r'"(?:[^"\\]|\\.)*"|\[(=*)\[.*?\]\1\]|--[^\n]*|[{}]', re.S)
_GLOBAL = re.compile(r"^([A-Za-z_]\w*)\s*=\s*", re.M)
_ESC = re.compile(rb"\\(?:(\d{1,3})|x([0-9a-fA-F]{2})|z\s*|u\{([0-9a-fA-F]+)\}|(.))", re.S)
_SIMPLE = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"a": b"\a", b"b": b"\b", b"f": b"\f",
           b"v": b"\v", b"\\": b"\\", b'"': b'"', b"'": b"'", b"\n": b"\n", b"\r": b"\n"}
_WORDS = {"true": True, "false": False, "nil": None, "inf": float("inf"),
          "-inf": float("-inf"), "nan": float("nan"), "-nan": float("nan")}


def read_text(path: Path) -> str:
    return Path(path).read_bytes().decode(ENCODING, ERRORS)


def as_bytes(s: str) -> bytes:
    """The bytes a parsed Lua string holds."""
    return s.encode(ENCODING, ERRORS)


def _unescape_bytes(m: re.Match) -> bytes:
    dec, hx, uni, ch = m.group(1), m.group(2), m.group(3), m.group(4)
    if dec is not None:
        return bytes([int(dec) & 0xFF])
    if hx is not None:
        return bytes([int(hx, 16)])
    if uni is not None:
        return chr(int(uni, 16)).encode(ENCODING)
    if ch is None:              # \z: skip following whitespace
        return b""
    return _SIMPLE.get(ch, ch)


def _string(raw: str) -> str:
    body = raw[1:-1]
    if "\\" not in body:
        return body
    return _ESC.sub(_unescape_bytes, as_bytes(body)).decode(ENCODING, ERRORS)


def _number(raw: str) -> int | float:
    try:
        return int(raw, 0) if not any(c in raw for c in ".eE") or raw.lower().startswith(("0x", "-0x")) \
            else float(raw)
    except ValueError:
        return float(raw)


def _long_string(raw: str) -> str:
    level = raw.index("[", 1) + 1
    body = raw[level:len(raw) - level]
    return body[1:] if body.startswith("\n") else body


def _err(text: str, pos: int, msg: str) -> SavedVarsError:
    line = text.count("\n", 0, pos) + 1
    return SavedVarsError(f"line {line}: {msg}")


def _scalar(text: str, m: re.Match) -> Any:
    kind = m.lastgroup
    if kind == "s":
        return _string(m.group("s"))
    if kind == "n":
        return _number(m.group("n"))
    if kind == "l":
        return _long_string(m.group("l"))
    if kind == "w":
        w = m.group("w")
        base = w.split("(", 1)[0]
        if base in _WORDS:
            return _WORDS[base]
        raise _err(text, m.start("w"), f"unexpected name {w!r} where a value belongs")
    raise _err(text, m.start(), "a value was expected")


def value_at(text: str, pos: int) -> tuple[Any, int]:
    """Parse the value starting at `pos` (leading whitespace allowed).
    Returns the value and the position after it."""
    m = _TOKEN.match(text, pos)
    if m is None:
        raise _err(text, pos, "unreadable text")
    if m.lastgroup != "p" or m.group("p") != "{":
        return _scalar(text, m), m.end()
    return _table(text, m.end())


def _table(text: str, pos: int) -> tuple[dict, int]:
    """Build the table whose `{` ends at `pos`, without recursion."""
    match = _TOKEN.match
    root: dict = {}
    # One frame per open table: [table, next array index, pending key or _NONE].
    stack = [[root, 1, _NONE]]
    while True:
        m = match(text, pos)
        if m is None:
            raise _err(text, pos, "unreadable text")
        pos = m.end()
        kind = m.lastgroup
        frame = stack[-1]
        if kind == "p":
            p = m.group("p")
            if p in ",;":
                continue
            if p == "}":
                if frame[2] is not _NONE:
                    raise _err(text, m.start(), "a key without a value")
                done = stack.pop()[0]
                if not stack:
                    return done, pos
                _put(stack[-1], done)
                continue
            if p == "{":
                stack.append([{}, 1, _NONE])
                continue
            if p == "[":
                key, pos = value_at(text, pos)
                m2 = _TOKEN.match(text, pos)
                if m2 is None or m2.lastgroup != "e" or not m2.group("e"):
                    raise _err(text, pos, "] expected after a key")
                pos = _expect_eq(text, m2.end())
                frame[2] = key
                m3 = _TOKEN.match(text, pos)
                if m3 is not None and m3.lastgroup == "p" and m3.group("p") == "{":
                    # The value is a table: keep the key pending on this frame.
                    stack.append([{}, 1, _NONE])
                    pos = m3.end()
                    continue
                if m3 is None:
                    raise _err(text, pos, "a value was expected")
                _put(frame, _scalar(text, m3))
                pos = m3.end()
                continue
            raise _err(text, m.start(), f"unexpected {p!r}")
        if kind == "w" and m.group("w").split("(", 1)[0] not in _WORDS:
            frame[2] = m.group("w")
            pos = _expect_eq(text, pos)
            m3 = _TOKEN.match(text, pos)
            if m3 is not None and m3.lastgroup == "p" and m3.group("p") == "{":
                stack.append([{}, 1, _NONE])
                pos = m3.end()
                continue
            if m3 is None:
                raise _err(text, pos, "a value was expected")
            _put(frame, _scalar(text, m3))
            pos = m3.end()
            continue
        if kind == "e":
            raise _err(text, m.start(), "unclosed table")
        _put(frame, _scalar(text, m))


class _NoKey:
    __slots__ = ()


_NONE = _NoKey()


def _put(frame: list, value: Any) -> None:
    """Store a finished value in `frame`: under its pending key, or as the
    next array item."""
    if frame[2] is not _NONE:
        if value is not None:
            frame[0][frame[2]] = value
        frame[2] = _NONE
    else:
        if value is not None:
            frame[0][frame[1]] = value
        frame[1] += 1


def _expect_eq(text: str, pos: int) -> int:
    m = _TOKEN.match(text, pos)
    if m is None or m.lastgroup != "p" or m.group("p") != "=":
        raise _err(text, pos, "= expected")
    return m.end()


def skip_value(text: str, pos: int) -> int:
    """The position after the value starting at `pos`, without building it."""
    m = _TOKEN.match(text, pos)
    if m is None:
        raise _err(text, pos, "unreadable text")
    if m.lastgroup != "p" or m.group("p") != "{":
        return m.end()
    depth, it = 1, _SKIP.finditer(text, m.end())
    for s in it:
        c = text[s.start()]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return s.end()
    raise _err(text, pos, "unclosed table")


def entries(text: str, pos: int) -> Iterator[tuple[Any, int]]:
    """(key, value position) of each entry of the table starting at `pos`,
    skipping the values. Array items get keys 1, 2, ..."""
    m = _TOKEN.match(text, pos)
    if m is None or m.lastgroup != "p" or m.group("p") != "{":
        raise _err(text, pos, "a table was expected")
    pos, index = m.end(), 1
    while True:
        m = _TOKEN.match(text, pos)
        if m is None:
            raise _err(text, pos, "unreadable text")
        kind = m.lastgroup
        if kind == "p" and m.group("p") in ",;":
            pos = m.end()
            continue
        if kind == "p" and m.group("p") == "}":
            return
        if kind == "p" and m.group("p") == "[":
            key, after = value_at(text, m.end())
            m2 = _TOKEN.match(text, after)
            if m2 is None or m2.lastgroup != "e" or not m2.group("e"):
                raise _err(text, after, "] expected after a key")
            vpos = _expect_eq(text, m2.end())
        elif kind == "w" and m.group("w").split("(", 1)[0] not in _WORDS:
            key, vpos = m.group("w"), _expect_eq(text, m.end())
        elif kind == "e":
            raise _err(text, m.start(), "unclosed table")
        else:
            key, vpos = index, m.start()
            index += 1
        yield key, vpos
        pos = skip_value(text, vpos)


def globals_in(text: str) -> dict[str, int]:
    """Each top-level global and the position of its value."""
    out: dict[str, int] = {}
    pos = 0
    while True:
        m = _GLOBAL.search(text, pos)
        if m is None:
            return out
        out[m.group(1)] = m.end()
        pos = skip_value(text, m.end())


def find(text: str, path: Iterable[Any], globals_: dict[str, int] | None = None) -> Any:
    """The value at `path` (a global's name, then keys), or None when any
    step is missing. Only that value is built."""
    path = list(path)
    if not path:
        raise ValueError("path is empty")
    g = globals_ if globals_ is not None else globals_in(text)
    if path[0] not in g:
        return None
    pos = g[path[0]]
    for key in path[1:]:
        if _TOKEN.match(text, pos).group("p") != "{":
            return None
        for k, vpos in entries(text, pos):
            if k == key:
                pos = vpos
                break
        else:
            return None
    return value_at(text, pos)[0]


def load(text: str) -> dict[str, Any]:
    """Every global of the file, built in full."""
    return {name: value_at(text, pos)[0] for name, pos in globals_in(text).items()}

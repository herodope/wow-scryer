"""A small CBOR (RFC 8949) decoder for data addons keep in SavedVariables
strings, such as C_EncodingUtil.SerializeCBOR or LibCBOR output.

decode(data) returns Python values: int, float, bytes, str, list, dict,
True/False/None. Tags are dropped (their content is returned). Undefined
decodes as None. Map keys that are lists or dicts become tuples or are
refused, since Python keys must be hashable.
"""
from __future__ import annotations

import struct
from typing import Any

_BREAK = object()
MAX_DEPTH = 200


class CBORError(ValueError):
    """The bytes are not well-formed CBOR."""


def decode(data: bytes) -> Any:
    """Decode exactly one CBOR item; trailing bytes are an error."""
    value, pos = _item(memoryview(bytes(data)), 0, 0)
    if value is _BREAK:
        raise CBORError("a break code outside an indefinite-length item")
    if pos != len(data):
        raise CBORError(f"{len(data) - pos} trailing byte(s) after the item")
    return value


def _need(buf: memoryview, pos: int, n: int) -> None:
    if pos + n > len(buf):
        raise CBORError("data ends inside an item")


def _arg(buf: memoryview, pos: int, info: int) -> tuple[int | None, int]:
    """The argument of an initial byte: its value, or None for indefinite."""
    if info < 24:
        return info, pos
    if info == 31:
        return None, pos
    size = {24: 1, 25: 2, 26: 4, 27: 8}.get(info)
    if size is None:
        raise CBORError(f"reserved additional information {info}")
    _need(buf, pos, size)
    return int.from_bytes(buf[pos:pos + size], "big"), pos + size


def _item(buf: memoryview, pos: int, depth: int) -> tuple[Any, int]:
    if depth > MAX_DEPTH:
        raise CBORError("nesting too deep")
    _need(buf, pos, 1)
    ib = buf[pos]
    pos += 1
    major, info = ib >> 5, ib & 0x1F
    if major == 7:
        return _simple(buf, pos, info)
    n, pos = _arg(buf, pos, info)
    if major == 0:
        if n is None:
            raise CBORError("indefinite length on an integer")
        return n, pos
    if major == 1:
        if n is None:
            raise CBORError("indefinite length on an integer")
        return -1 - n, pos
    if major in (2, 3):
        if n is None:
            parts = []
            while True:
                part, pos = _item(buf, pos, depth + 1)
                if part is _BREAK:
                    break
                if not isinstance(part, (bytes, str)) or isinstance(part, str) != (major == 3):
                    raise CBORError("a chunk of the wrong type in an indefinite string")
                parts.append(part)
            return (b"".join(parts) if major == 2 else "".join(parts)), pos
        _need(buf, pos, n)
        raw = bytes(buf[pos:pos + n])
        if major == 2:
            return raw, pos + n
        try:
            return raw.decode("utf-8"), pos + n
        except UnicodeDecodeError as exc:
            raise CBORError(f"text string is not UTF-8: {exc}") from exc
    if major == 4:
        out = []
        count = 0
        while n is None or count < n:
            v, pos = _item(buf, pos, depth + 1)
            if v is _BREAK:
                if n is not None:
                    raise CBORError("a break code inside a definite-length array")
                break
            out.append(v)
            count += 1
        return out, pos
    if major == 5:
        out: dict = {}
        count = 0
        while n is None or count < n:
            k, pos = _item(buf, pos, depth + 1)
            if k is _BREAK:
                if n is not None:
                    raise CBORError("a break code inside a definite-length map")
                break
            v, pos = _item(buf, pos, depth + 1)
            if v is _BREAK:
                raise CBORError("a map key without a value")
            if isinstance(k, list):
                k = tuple(k)
            try:
                out[k] = v
            except TypeError as exc:
                raise CBORError(f"unhashable map key {type(k).__name__}") from exc
            count += 1
        return out, pos
    if major == 6:
        if n is None:
            raise CBORError("indefinite length on a tag")
        v, pos = _item(buf, pos, depth + 1)
        if v is _BREAK:
            raise CBORError("a tag without content")
        return v, pos
    raise CBORError(f"unknown major type {major}")


def _simple(buf: memoryview, pos: int, info: int) -> tuple[Any, int]:
    if info == 20:
        return False, pos
    if info == 21:
        return True, pos
    if info in (22, 23):
        return None, pos
    if info == 31:
        return _BREAK, pos
    if info < 20:
        return None, pos                # unassigned simple value
    if info == 24:
        _need(buf, pos, 1)
        return None, pos + 1
    fmt = {25: ">e", 26: ">f", 27: ">d"}.get(info)
    if fmt is None:
        raise CBORError(f"reserved simple value {info}")
    size = struct.calcsize(fmt)
    _need(buf, pos, size)
    return struct.unpack(fmt, buf[pos:pos + size])[0], pos + size

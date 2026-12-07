"""Readers of the page data that a web framework puts into the server HTML.

A framework that draws a page in the browser sends the data of the page with the HTML. `page_data_roots` reads each known form and gives the data as plain Python values (dict, list, str, number, None). A form that does not parse gives nothing: the caller then has only the DOM, as before.

Forms:

- `<script type="application/json">`: Next.js Pages Router (`__NEXT_DATA__`), Angular (`ng-state`), Remix and others. Nuxt 3 (`__NUXT_DATA__`) uses the devalue index form, see `_unflatten_devalue`.
- `<script type="application/ld+json">`: schema.org data. Only `articleBody` and `text` can be a body, so the reader keeps the other properties short.
- An assignment in an inline script, `name = {...}`, `name = [...]`, or `name = JSON.parse("...")`: Apollo (`__APOLLO_STATE__`), Redux and Vuex (`__PRELOADED_STATE__`, `__INITIAL_STATE__`), Arc (`Fusion.globalContent`), and the same pattern with other names. The value can be JSON or a JavaScript literal.
- `name = (function(a, b){return {...}}(x, y))`: Nuxt 2 (`__NUXT__`).
- `self.__next_f.push([1, "..."])`: the React Server Components stream of the Next.js App Router.
"""

from __future__ import annotations

import json
import re
from typing import Any

# A value in an inline script that is shorter than this cannot hold a body.
_MIN_VALUE_CHARS = 300
_MAX_SCRIPT_CHARS = 8_000_000
_MAX_ASSIGNMENTS = 200
_MAX_DEPTH = 200

_ASSIGNMENT_RE = re.compile(r"(?<=[\w$\]])\s*=\s*(?=(\{|\[|JSON\.parse\(|\(function\s*\())")
_IIFE_HEAD_RE = re.compile(r"\(function\s*\(([^)]*)\)\s*\{\s*return\s*")
_IIFE_CALL_RE = re.compile(r"\s*;?\s*\}\s*\(")
_NEXT_F_RE = re.compile(r'self\.__next_f\.push\(\[1,\s*("(?:[^"\\]|\\.)*")\]\)')
_FLIGHT_REF_RE = re.compile(r"\$[0-9a-f]+")
_LD_BODY_KEYS = ("articleBody", "text")
_JSON_DECODER = json.JSONDecoder()


def page_data_roots(tree) -> list[Any]:
    """The page data values of an lxml HTML tree, in document order."""
    roots: list[Any] = []
    flight_chunks: list[str] = []
    for script in tree.xpath("//script[not(@src)]"):
        text = script.text or ""
        if not text.strip() or len(text) > _MAX_SCRIPT_CHARS:
            continue
        kind = (script.get("type") or "").strip().lower()
        if kind == "application/json":
            value = _json_or_none(text)
            if script.get("id") == "__NUXT_DATA__":
                value = _unflatten_devalue(value)
            if isinstance(value, (dict, list)):
                roots.append(value)
        elif kind == "application/ld+json":
            value = _json_or_none(text)
            if isinstance(value, (dict, list)):
                roots.append(_ld_bodies(value))
        elif kind in ("", "text/javascript", "application/javascript", "module"):
            flight_chunks.extend(_json_or_none(match.group(1)) or "" for match in _NEXT_F_RE.finditer(text))
            roots.extend(_assigned_values(text))
    if flight_chunks:
        roots.extend(_flight_values("".join(flight_chunks)))
    return roots


def _json_or_none(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


# --- schema.org (JSON-LD) ---

def _ld_bodies(node: Any, depth: int = 0, *, body: bool = False) -> Any:
    """The JSON-LD value with long strings only in the body properties: a long `description` is not the article."""
    if depth > _MAX_DEPTH:
        return None
    if isinstance(node, dict):
        return {key: _ld_bodies(value, depth + 1, body=key in _LD_BODY_KEYS) for key, value in node.items()}
    if isinstance(node, list):
        return [_ld_bodies(value, depth + 1) for value in node]
    if isinstance(node, str) and not body and len(node) >= _MIN_VALUE_CHARS:
        return None
    return node


# --- Nuxt 3 (devalue) ---

def _unflatten_devalue(data: Any) -> Any:
    """The value of a devalue `stringify` array: each item refers to other items by index, item 0 is the root."""
    if not isinstance(data, list) or not data:
        return None
    done: dict[int, Any] = {}

    def value_at(index: Any, depth: int) -> Any:
        if not isinstance(index, int) or isinstance(index, bool) or index < 0 or index >= len(data) or depth > _MAX_DEPTH:
            return None  # negative indexes are undefined, holes, and special numbers
        if index in done:
            return done[index]
        item = data[index]
        if isinstance(item, dict):
            result: Any = {}
            done[index] = result
            for key, ref in item.items():
                result[key] = value_at(ref, depth + 1)
        elif isinstance(item, list):
            if item and isinstance(item[0], str):
                # A tagged value: ["Reactive", i], ["Ref", i], ["Set", i, ...], ["Map", k, v, ...], ["null", key, i, ...], ["Date", text].
                tag, rest = item[0], item[1:]
                done[index] = None
                if tag == "null":
                    result = {str(rest[n]): value_at(rest[n + 1], depth + 1) for n in range(0, len(rest) - 1, 2)}
                elif tag in ("Set", "Map"):
                    result = [value_at(ref, depth + 1) for ref in rest]
                elif tag in ("Date", "RegExp", "BigInt", "Object"):
                    result = None
                else:
                    result = value_at(rest[0], depth + 1) if rest else None
                done[index] = result
            else:
                result = []
                done[index] = result
                result.extend(value_at(ref, depth + 1) for ref in item)
        else:
            result = item
            done[index] = result
        return result

    return value_at(0, 0)


# --- assignments in inline scripts ---

def _assigned_values(script: str) -> list[Any]:
    values: list[Any] = []
    position = 0
    for _ in range(_MAX_ASSIGNMENTS):
        match = _ASSIGNMENT_RE.search(script, position)
        if match is None:
            break
        start = match.end()
        position = start + 1
        try:
            if match.group(1) == "JSON.parse(":
                text, end = _js_string(script, _skip_space(script, start + len("JSON.parse(")))
                value = json.loads(text)
            elif match.group(1) in ("{", "["):
                try:
                    value, end = _JSON_DECODER.raw_decode(script, start)
                except ValueError:
                    value, end = _js_value(script, start, 0)
                    value = _without_params(value, {})
            else:
                value, end = _iife_value(script, start)
        except (ValueError, IndexError):
            continue
        position = end
        if end - start >= _MIN_VALUE_CHARS and isinstance(value, (dict, list)):
            values.append(value)
    return values


class _Param:
    """A parameter name inside the function body of the Nuxt 2 form; the call gives its value."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


_NUMBER_RE = re.compile(r"[-+]?(?:0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": ""}
_CONSTANTS = {"true": True, "false": False, "null": None, "undefined": None, "NaN": None, "Infinity": None}


def _skip_space(src: str, pos: int) -> int:
    while pos < len(src) and src[pos].isspace():
        pos += 1
    return pos


def _js_string(src: str, pos: int) -> tuple[str, int]:
    quote = src[pos]
    if quote not in "\"'":
        raise ValueError("no string")
    parts: list[str] = []
    pos += 1
    while True:
        char = src[pos]
        if char == quote:
            return "".join(parts), pos + 1
        if char == "\n":
            raise ValueError("open string")
        if char != "\\":
            end = pos + 1
            while src[end] not in (quote, "\\", "\n"):
                end += 1
            parts.append(src[pos:end])
            pos = end
            continue
        escape = src[pos + 1]
        if escape == "u" and src[pos + 2] == "{":
            close = src.index("}", pos)
            parts.append(chr(int(src[pos + 3:close], 16)))
            pos = close + 1
        elif escape == "u":
            parts.append(chr(int(src[pos + 2:pos + 6], 16)))
            pos += 6
        elif escape == "x":
            parts.append(chr(int(src[pos + 2:pos + 4], 16)))
            pos += 4
        else:
            parts.append(_ESCAPES.get(escape, escape))
            pos += 2


def _js_value(src: str, pos: int, depth: int) -> tuple[Any, int]:
    """One JavaScript literal at `pos`: JSON plus bare keys, single quotes, `undefined`, `void 0`, and parameter names. Other code is a `ValueError`."""
    if depth > _MAX_DEPTH:
        raise ValueError("too deep")
    pos = _skip_space(src, pos)
    char = src[pos]
    if char == "{":
        result: dict[str, Any] = {}
        pos = _skip_space(src, pos + 1)
        while src[pos] != "}":
            if src[pos] in "\"'":
                key, pos = _js_string(src, pos)
            else:
                match = _NAME_RE.match(src, pos) or _NUMBER_RE.match(src, pos)
                if match is None:
                    raise ValueError("no key")
                key, pos = match.group(0), match.end()
            pos = _skip_space(src, pos)
            if src[pos] != ":":
                raise ValueError("no colon")
            result[key], pos = _js_value(src, pos + 1, depth + 1)
            pos = _skip_space(src, pos)
            if src[pos] == ",":
                pos = _skip_space(src, pos + 1)
            elif src[pos] != "}":
                raise ValueError("no comma")
        return result, pos + 1
    if char == "[":
        items, pos = _js_items(src, pos + 1, "]", depth)
        return items, pos
    if char in "\"'":
        text, pos = _js_string(src, pos)
        return _surrogates_joined(text), pos
    match = _NUMBER_RE.match(src, pos)
    if match is not None:
        return 0, match.end()  # the number value has no use for the body search
    match = _NAME_RE.match(src, pos)
    if match is None:
        raise ValueError("no value")
    name, pos = match.group(0), match.end()
    if name in _CONSTANTS:
        return _CONSTANTS[name], pos
    if name == "void":
        match = _NUMBER_RE.match(src, _skip_space(src, pos))
        if match is None:
            raise ValueError("void")
        return None, match.end()
    after = _skip_space(src, pos)
    if name == "new":
        match = _NAME_RE.match(src, after)
        if match is None or match.group(0) != "Date":
            raise ValueError("new")
        name, after = "Date", _skip_space(src, match.end())
    if src[after] == "(":
        if name not in ("Date", "Array"):
            raise ValueError("call")
        _, pos = _js_items(src, after + 1, ")", depth)
        return None, pos
    if name in ("function", "new", "return", "this", "typeof", "class", "async", "await"):
        raise ValueError("code")
    return _Param(name), pos


def _js_items(src: str, pos: int, close: str, depth: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    pos = _skip_space(src, pos)
    while src[pos] != close:
        if src[pos] == ",":  # a hole
            items.append(None)
            pos = _skip_space(src, pos + 1)
            continue
        value, pos = _js_value(src, pos, depth + 1)
        items.append(value)
        pos = _skip_space(src, pos)
        if src[pos] == ",":
            pos = _skip_space(src, pos + 1)
        elif src[pos] != close:
            raise ValueError("no comma")
    return items, pos + 1


def _surrogates_joined(text: str) -> str:
    """`\\ud83d\\ude00` escapes give two surrogate characters; join each pair, and replace a single one, so the text can be encoded."""
    if not any("\ud800" <= char <= "\udfff" for char in text):
        return text
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _without_params(node: Any, values: dict[str, Any], depth: int = 0) -> Any:
    if isinstance(node, _Param):
        return values.get(node.name)
    if depth > _MAX_DEPTH:
        return None
    if isinstance(node, dict):
        return {key: _without_params(value, values, depth + 1) for key, value in node.items()}
    if isinstance(node, list):
        return [_without_params(value, values, depth + 1) for value in node]
    return node


def _iife_value(src: str, pos: int) -> tuple[Any, int]:
    head = _IIFE_HEAD_RE.match(src, pos)
    if head is None:
        raise ValueError("no function")
    names = [name.strip() for name in head.group(1).split(",") if name.strip()]
    body, pos = _js_value(src, head.end(), 0)
    call = _IIFE_CALL_RE.match(src, pos)
    if call is None:
        raise ValueError("no call")
    arguments, pos = _js_items(src, call.end(), ")", 0)
    values = {name: _without_params(value, {}) for name, value in zip(names, arguments)}
    return _without_params(body, values), pos


# --- Next.js App Router (React Server Components stream) ---

def _flight_values(stream: str) -> list[Any]:
    """The JSON rows of the stream, with each reference to a text row (`"$1a"`) replaced by that text.

    A row is `<hex id>:<json>\\n`, `<hex id>:<tag><json>\\n`, or a text row `<hex id>:T<hex byte length>,<text>` that has no line end.
    """
    data = stream.encode("utf-8", "surrogatepass")
    texts: dict[str, str] = {}
    values: list[Any] = []
    pos = 0
    while pos < len(data):
        colon = data.find(b":", pos, pos + 12)
        if colon < 0:
            break
        row_id = data[pos:colon].decode("ascii", "replace")
        if data[colon + 1:colon + 2] == b"T":
            comma = data.find(b",", colon, colon + 12)
            if comma < 0:
                break
            try:
                length = int(data[colon + 2:comma], 16)
            except ValueError:
                break
            texts[row_id] = data[comma + 1:comma + 1 + length].decode("utf-8", "replace")
            pos = comma + 1 + length
            continue
        end = data.find(b"\n", colon)
        if end < 0:
            end = len(data)
        row = data[colon + 1:end].decode("utf-8", "replace")
        value = _json_or_none(row) if row[:1] in ("{", "[") else None
        if isinstance(value, (dict, list)):
            values.append(value)
        pos = end + 1
    if not texts:
        return values

    def with_texts(node: Any, depth: int = 0) -> Any:
        if isinstance(node, str):
            return texts.get(node[1:], node) if _FLIGHT_REF_RE.fullmatch(node) else node
        if depth > _MAX_DEPTH:
            return None
        if isinstance(node, dict):
            return {key: with_texts(value, depth + 1) for key, value in node.items()}
        if isinstance(node, list):
            return [with_texts(value, depth + 1) for value in node]
        return node

    return [with_texts(value) for value in values]

"""Operational transformation for plain text, used by live document editing.

An operation is a list that walks over the whole document:

* a positive int keeps that many characters,
* a negative int deletes that many characters,
* a string is inserted.

Lengths count Unicode code points, so every client must convert if its text
widget counts differently (Qt and JavaScript both use UTF-16 units).
"""

from __future__ import annotations

Op = list  # list[int | str]


class OpError(ValueError):
    """The operation is malformed or does not fit the document."""


def _push(op: Op, part: int | str) -> None:
    """Append a part, merging it with the last one. Inserts go before deletes."""
    if part == 0 or part == "":
        return
    if isinstance(part, str):
        if op and isinstance(op[-1], str):
            op[-1] += part
        elif op and isinstance(op[-1], int) and op[-1] < 0:
            if len(op) > 1 and isinstance(op[-2], str):
                op[-2] += part
            else:
                op.insert(len(op) - 1, part)
        else:
            op.append(part)
    elif op and isinstance(op[-1], int) and (op[-1] > 0) == (part > 0):
        op[-1] += part
    else:
        op.append(part)


def check(op: object) -> Op:
    """Validate an operation that came over the network."""
    if not isinstance(op, list) or len(op) > 100_000:
        raise OpError("bad operation")
    for part in op:
        if isinstance(part, bool) or not isinstance(part, (int, str)) or part == 0 or part == "":
            raise OpError("bad operation part")
    return op


def base_len(op: Op) -> int:
    return sum(abs(p) for p in op if isinstance(p, int))


def is_noop(op: Op) -> bool:
    return all(isinstance(p, int) and p > 0 for p in op)


def apply(text: str, op: Op) -> str:
    if base_len(op) != len(text):
        raise OpError("operation does not fit the document")
    out, pos = [], 0
    for part in op:
        if isinstance(part, str):
            out.append(part)
        elif part > 0:
            out.append(text[pos : pos + part])
            pos += part
        else:
            pos -= part
    return "".join(out)


def diff(old: str, new: str) -> Op:
    """The smallest single replacement that turns old into new."""
    limit = min(len(old), len(new))
    start = 0
    while start < limit and old[start] == new[start]:
        start += 1
    end = 0
    while end < limit - start and old[-1 - end] == new[-1 - end]:
        end += 1
    op: Op = []
    _push(op, start)
    _push(op, new[start : len(new) - end])
    _push(op, -(len(old) - start - end))
    _push(op, end)
    return op


class _Reader:
    """Hands out an operation in pieces of a requested size."""

    def __init__(self, op: Op):
        self.parts = list(op)
        self.i = 0

    def peek(self):
        return self.parts[self.i] if self.i < len(self.parts) else None

    def take(self, n: int | None = None):
        part = self.parts[self.i]
        if n is None or (len(part) if isinstance(part, str) else abs(part)) == n:
            self.i += 1
            return part
        if isinstance(part, str):
            self.parts[self.i] = part[n:]
            return part[:n]
        sign = 1 if part > 0 else -1
        self.parts[self.i] = part - sign * n
        return sign * n


def compose(a: Op, b: Op) -> Op:
    """One operation with the effect of a followed by b."""
    ra, rb, out = _Reader(a), _Reader(b), []
    while True:
        pa, pb = ra.peek(), rb.peek()
        if pa is None and pb is None:
            return out
        if isinstance(pa, int) and pa < 0:
            _push(out, ra.take())
            continue
        if isinstance(pb, str):
            _push(out, rb.take())
            continue
        if pa is None or pb is None:
            raise OpError("operations do not follow each other")
        n = min(len(pa) if isinstance(pa, str) else pa, abs(pb))
        xa, xb = ra.take(n), rb.take(n)
        if xb > 0:
            _push(out, xa)
        elif isinstance(xa, int):
            _push(out, -n)


def transform(a: Op, b: Op) -> tuple[Op, Op]:
    """Return (a2, b2) so that a then b2 equals b then a2.

    When both insert at the same place, a's text comes first.
    """
    ra, rb = _Reader(a), _Reader(b)
    a2: Op = []
    b2: Op = []
    while True:
        pa, pb = ra.peek(), rb.peek()
        if pa is None and pb is None:
            return a2, b2
        if isinstance(pa, str):
            text = ra.take()
            _push(a2, text)
            _push(b2, len(text))
            continue
        if isinstance(pb, str):
            text = rb.take()
            _push(a2, len(text))
            _push(b2, text)
            continue
        if pa is None or pb is None:
            raise OpError("operations start from different documents")
        n = min(abs(pa), abs(pb))
        xa, xb = ra.take(n), rb.take(n)
        if xa > 0 and xb > 0:
            _push(a2, n)
            _push(b2, n)
        elif xa < 0 < xb:
            _push(a2, -n)
        elif xb < 0 < xa:
            _push(b2, -n)


def move_cursor(pos: int, op: Op) -> int:
    """Where a cursor at pos ends up after op."""
    seen, new = 0, pos
    for part in op:
        if seen > pos:
            break
        if isinstance(part, str):
            new += len(part)
        elif part > 0:
            seen += part
        else:
            new -= min(-part, max(0, pos - seen))
            seen -= part
    return max(0, new)

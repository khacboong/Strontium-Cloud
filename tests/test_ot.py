import random

import pytest

from strontium import ot


def random_op(rng, text):
    op, pos = [], 0
    while pos < len(text):
        n = rng.randint(1, len(text) - pos)
        choice = rng.random()
        if choice < 0.3:
            ot._push(op, "".join(rng.choice("abc😀\n") for _ in range(rng.randint(1, 4))))
        elif choice < 0.6:
            ot._push(op, -n)
            pos += n
        else:
            ot._push(op, n)
            pos += n
    if rng.random() < 0.3:
        ot._push(op, "end")
    return op


def test_transform_and_compose_agree():
    rng = random.Random(7)
    for _ in range(3000):
        text = "".join(rng.choice("xyz😀\n") for _ in range(rng.randint(0, 20)))
        a, b = random_op(rng, text), random_op(rng, text)
        a2, b2 = ot.transform(a, b)
        merged = ot.apply(ot.apply(text, a), b2)
        assert merged == ot.apply(ot.apply(text, b), a2)
        assert ot.apply(text, ot.compose(a, b2)) == merged


def test_diff():
    for old, new in [("", ""), ("", "a"), ("aa", "a"), ("abc", "axc"), ("aaa", "aaaa"), ("ab", "")]:
        assert ot.apply(old, ot.diff(old, new)) == new


def test_bad_operations():
    for bad in ("x", [0], [True], [1.5], [None], [""]):
        with pytest.raises(ot.OpError):
            ot.check(bad)
    with pytest.raises(ot.OpError):
        ot.apply("abc", [2])

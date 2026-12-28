"""A query is grown from a list of small numbers, so a failing query shrinks by shrinking the list.

Whatever the list holds, the generator turns it into a valid query with one right answer. That is
why the shrinker cannot wander into queries whose result is a matter of luck. The idea is
Hypothesis's internal shrinking, cut down to what is needed here."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class Choices:
    def __init__(self, given: list[int] | None = None, seed: int | None = None, limit: int = 600):
        self.given = given
        self.rng = random.Random(seed)
        self.limit = limit
        self.made: list[int] = []
        self.spans: list[tuple[str, int, int]] = []

    def pick(self, n: int) -> int:
        """A number below n. 0 is always the simplest option."""
        i = len(self.made)
        if i >= self.limit:
            v = 0
        elif self.given is None:
            v = self.rng.randrange(n)
        else:
            v = self.given[i] % n if i < len(self.given) else 0
        self.made.append(v)
        return v

    def chance(self, one_in: int) -> bool:
        return self.pick(one_in) == one_in - 1

    def of(self, options):
        return options[self.pick(len(options))]

    @contextmanager
    def span(self, label: str) -> Iterator[None]:
        start = len(self.made)
        yield
        self.spans.append((label, start, len(self.made)))


def shorter(made: list[int], spans: list[tuple[str, int, int]]) -> Iterator[list[int]]:
    """Simpler lists to try, biggest cuts first."""
    big_first = sorted(set(spans), key=lambda s: s[1] - s[2])
    for label, a, b in big_first:
        for other, c, d in big_first:
            if other == label and a <= c and d <= b and d - c < b - a:
                yield made[:a] + made[c:d] + made[b:]
        yield made[:a] + made[b:]
        if any(made[a:b]):
            yield made[:a] + [0] * (b - a) + made[b:]
    for size in (8, 4, 2, 1):
        for i in range(0, len(made), size):
            yield made[:i] + made[i + size :]
    for i, v in enumerate(made):
        for lower in {0, v // 2, v - 1} - {v, -1}:
            yield made[:i] + [lower] + made[i + 1 :]


def shrink(best, step: Callable, size: Callable, still_fails: Callable, budget: int):
    """Take the first simpler candidate that still fails, then start again from it."""
    seen: set = set()
    while budget > 0:
        for cand in step(best):
            key = repr(cand)
            if key in seen or size(cand) >= size(best):
                continue
            seen.add(key)
            budget -= 1
            if still_fails(cand):
                best = cand
                break
            if budget <= 0:
                return best
        else:
            return best
    return best

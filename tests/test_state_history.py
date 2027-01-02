"""`ZoneState.recent` / `mean` against their plain definition: read the history from its end
and stop at the first point older than the window. Same values, same order, same bits."""

import random
from datetime import timedelta

import pytest

from common.mqtt import SensorReading
from edge.controller.state import HISTORY, Series, ZoneState

from .controller_utils import NOON

WINDOWS = [timedelta(0)] + [timedelta(minutes=m) for m in (1, 30, 60, 437, 720, 1440, 3000)]


def plain_recent(points, now, window):
    out = []
    for t, v in reversed(points):
        if now - t > window:
            break
        out.append(v)
    return out


def plain_mean(points, now, window):
    values = plain_recent(points, now, window)
    return sum(values) / len(values) if values else None


def check(zs: ZoneState, points, now):
    for w in WINDOWS:
        assert zs.recent("temperature", now, w) == plain_recent(points, now, w)
        assert zs.mean("temperature", now, w) == plain_mean(points, now, w)


@pytest.mark.parametrize("seed", range(30))
def test_recent_and_mean_follow_their_definition(seed):
    """Late, equal and missing timestamps, `erreur` readings, gaps, and readings that arrive
    between two calls with the same `now`; the history is pruned as a plain list would be."""
    rng = random.Random(seed)
    zs, points, t = ZoneState("z1"), [], NOON
    for _ in range(1200):
        t += timedelta(seconds=rng.choice([0, 10, 30, 30, 60, 300]))
        if rng.random() < 0.01:  # the node is silent for hours
            t += timedelta(hours=rng.uniform(1, 30))
        ts = t
        if rng.random() < 0.1:  # late, sometimes by more than a window, or ahead
            ts -= timedelta(seconds=rng.choice([1, 45, 4000, 50_000, 100_000, -600]))
        bad = rng.random() < 0.05
        r = SensorReading(ts=ts, valeur=rng.uniform(-5, 45), unite="°C", noeud="n",
                          qualite="erreur" if bad else "ok")  # fmt: skip
        zs.on_reading("temperature", r)
        if not bad:
            points.append((r.ts, r.valeur))
            while points and r.ts - points[0][0] > HISTORY:
                points.pop(0)
        if rng.random() < 0.15:
            check(zs, points, t)
            check(zs, points, t - timedelta(seconds=rng.choice([20, 7200])))  # clock set back
    h = zs.history["temperature"]
    assert list(h) == points and list(reversed(h)) == points[::-1] and len(h) == len(points)
    assert h[0] == points[0] and h[-1] == points[-1]


def test_without_history():
    zs = ZoneState("z1")
    assert zs.recent("temperature", NOON, HISTORY) == []
    assert zs.mean("temperature", NOON, HISTORY) is None


def test_memory_follows_the_pruned_history():
    h = Series()
    for i in range(50):
        h.append((NOON + timedelta(seconds=i), float(i)))
        if len(h) > 5:
            h.popleft()
    assert {len(getattr(h, name)) for name in Series.__slots__} == {5}

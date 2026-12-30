"""Outdoor T° probe (docs/06 §1.2): a measure, watched like the others, given to the forecast."""

import numpy as np

from sim.scenario import Scenario, run_fast

from .controller_utils import NOON, ctx, feed, greenhouse, minutes

from common.mqtt import SensorType, decode  # isort: skip
from edge.controller import forecast as F  # isort: skip
from edge.controller.state import GreenhouseState  # isort: skip


class Spy:
    """Forecaster that keeps the frame it was given."""

    def predict(self, frame):
        self.frame = frame


def test_probe_of_one_node_reaches_the_forecast_of_every_zone():
    gh, s = greenhouse(), GreenhouseState()
    for i in range(6):
        t = NOON - minutes(10 * (5 - i) + 1)
        feed(s, "z1", "temperature_ext", 4.0 + i / 10, t)
        feed(s, "z2", "temperature", 20, t)
    spy = Spy()
    F.Level2(spy, dehors=F.outdoor_history(s)).evaluate(ctx(gh, s, "z2", NOON))
    grid = F.prepare(spy.frame)
    assert np.allclose(grid["t_ext"].dropna().iloc[:6], [4.0, 4.1, 4.2, 4.3, 4.4, 4.5])


def test_without_a_probe_the_input_stays_empty():
    s = GreenhouseState()
    feed(s, "z1", "temperature", 20, NOON)
    assert F.outdoor_history(s) is None
    frame = F.history_frame(s.zone("z1"), NOON, None)
    assert "t_ext" not in frame and F.prepare(frame)["t_ext"].isna().all()


def test_probe_of_the_simulator_reports_the_weather_and_is_optional():
    """`hiver_gel`: -5 °C outdoors from 21:00."""
    from dataclasses import replace

    topic = f"serre/z1/capteur/{SensorType.TEMPERATURE_EXT}"
    values = {}
    for sonde in (False, True):
        run = run_fast(replace(Scenario.load("hiver_gel"), sonde_ext=sonde, duree_h=3.5))
        values[sonde] = [decode(t, p).valeur for t, p in run.log if t == topic]
    assert values[False] == []
    assert abs(np.mean(values[True][-20:]) + 5) < 0.3

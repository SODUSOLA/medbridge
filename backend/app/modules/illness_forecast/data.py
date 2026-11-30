"""SIMULATED weekly weather and malaria counts, fixed seed.

IMPORTANT: this generator CREATES the relationship between weather and cases. Good results on
this data only show the pipeline can recover a simulated pattern. They are not evidence of
real-world accuracy. The recent heavy-rain scenario is placed relative to today and is not a
record of actual weather anywhere. The scenario strength (PULSE_MM) was tuned for the demo."""
from datetime import date, timedelta

import numpy as np

WEEKS = 156
CONDITION = "malaria"
PULSE_MM = 90.0         # tuned demo input: extra rain in the last PULSE_WEEKS weeks
PULSE_WEEKS = 5
# per facility: (seed offset, baseline weekly cases, rain sensitivity, share of the rain pulse).
# Tuned for the demo so the three calculated factors land in 1.15-1.40. These are inputs to the
# simulation only; model outputs are never overridden.
FACILITY_PARAMS = {"R": (11, 42.0, 1.00, 1.00), "A": (23, 36.0, 0.95, 1.00), "B": (37, 46.0, 1.00, 0.55)}


def latest_complete_week(today: date) -> date:
    """Monday of the most recent fully finished Monday-to-Sunday week."""
    return today - timedelta(days=today.weekday()) - timedelta(days=7)


def simulate(key: str, as_of_week: date, seed: int = 2026, weeks: int = WEEKS,
             pulse_mm: float = PULSE_MM) -> list[dict]:
    off, base, sens, pulse_share = FACILITY_PARAMS[key]
    rng = np.random.default_rng(seed + off)
    pad = 8
    n = weeks + pad
    starts = [as_of_week - timedelta(days=7 * (n - 1 - i)) for i in range(n)]
    woy = np.array([s.isocalendar()[1] for s in starts], dtype=float)
    ang = 2 * np.pi * woy / 52.0
    rain_base = 55 + 45 * np.sin(ang - 1.1)
    rain = np.clip(rain_base * np.exp(rng.normal(0, 0.45, n)), 0, None)
    temp = 27.5 + 2.5 * np.cos(ang - 0.7) + rng.normal(0, 0.6, n)
    hum = 75 + 8 * np.sin(ang - 1.1) + rng.normal(0, 2.0, n)
    rain[-PULSE_WEEKS:] += pulse_mm * pulse_share          # simulated recent heavy-rain scenario
    # cases respond to rain 2-4 weeks earlier and to temperature 2-3 weeks earlier
    log_mu = np.full(n, np.log(base))
    for i in range(4, n):
        lag_rain = rain[i - 4:i - 1].mean()
        lag_temp = temp[i - 3:i - 1].mean()
        log_mu[i] += sens * 0.0055 * (lag_rain - 60) + 0.05 * (lag_temp - 27.5) \
            + 0.10 * np.sin(ang[i] - 1.6)
    cases = rng.poisson(np.exp(log_mu))
    out = []
    for i in range(pad, n):
        out.append({"week_start": starts[i], "rainfall_mm": float(round(rain[i], 1)),
                    "mean_temp_c": float(round(temp[i], 2)), "mean_humidity": float(round(hum[i], 1)),
                    "cases": int(cases[i])})
    return out


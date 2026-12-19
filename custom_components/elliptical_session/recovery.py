"""Heart-rate recovery after a session: how fast the heart rate drops once you stop.

HRR1 is the drop from the heart rate when you stop pedalling to one minute later,
HRR2 the same at two minutes. A drop of 12 bpm or less in the first minute is the
usual research threshold for a slow recovery (Cole et al., NEJM 1999); the bands
above it are only a rough guide. Your own trend, measured the same way each time,
says more than the bands.
"""

from __future__ import annotations

from statistics import median
from typing import Any

RECOVERY_SECONDS = 120  # measured after the pedals stop
STOP_WAIT_SECONDS = 60  # time to stop pedalling and get off after Stop
MAX_GAP_SECONDS = 10  # longer without heart rate: no result
MIN_EFFORT = 0.75  # heart rate at the stop, as a share of max, needed for a grade
PEAK_BEFORE = 15  # the stop heart rate is the highest within this window around the stop
PEAK_AFTER = 10  # (a wrist band lags a few seconds)
RESUME_SECONDS = 3  # pedalling this long during recovery cancels it
TREND_SESSIONS = 10

# (lowest HRR1, grade): first match from the top
GRADES = [(31, "excellent"), (21, "good"), (13, "fair"), (float("-inf"), "slow")]

REASON_TEXT = {
    "kept_pedalling": "you kept pedalling",
    "pedalled": "you pedalled during the recovery",
    "no_heart_rate": "the heart rate dropped out",
    "new_session": "a new session started",
    "low_effort": "the session didn't end with enough effort",
}


def grade(hrr1: int) -> str:
    return next(name for low, name in GRADES if hrr1 >= low)


def _mean_between(series: list[tuple[float, float]], lo: float, hi: float) -> float | None:
    vals = [hr for t, hr in series if lo <= t <= hi and hr]
    return sum(vals) / len(vals) if vals else None


def evaluate(
    before: list[tuple[float, float]],
    after: list[tuple[float, float]],
    max_hr: float,
    previous: list[int],
) -> dict[str, Any]:
    """Result from heart rate around the stop.

    before: (seconds relative to the stop, bpm) up to the stop, negative times
    after:  (seconds after the stop, bpm) for the recovery
    previous: earlier graded HRR1 values, oldest first
    """
    around = [hr for t, hr in before + after if -PEAK_BEFORE <= t <= PEAK_AFTER and hr]
    peak = max(around) if around else None
    hr60 = _mean_between(after, 57, 63)
    hr120 = _mean_between(after, 114, RECOVERY_SECONDS)
    if peak is None or hr60 is None or hr120 is None:
        return {"status": "cancelled", "reason": "no_heart_rate"}
    hrr1 = round(peak - hr60)
    hrr2 = round(peak - hr120)
    out: dict[str, Any] = {
        "status": "done",
        "hr_stop": round(peak),
        "hr_60": round(hr60),
        "hr_120": round(hr120),
        "hrr1": hrr1,
        "hrr2": hrr2,
        "grade": None,
        "series": [[round(t), round(hr)] for t, hr in after if hr],  # seconds after the stop, bpm
    }
    if peak < MIN_EFFORT * max_hr:
        out["reason"] = "low_effort"
        return out
    out["grade"] = grade(hrr1)
    recent = previous[-TREND_SESSIONS:]
    if len(recent) >= 3:
        out["usual"] = round(median(recent))
        out["vs_usual"] = hrr1 - out["usual"]
    return out


def describe(result: dict[str, Any]) -> str:
    """One line for the logbook."""
    if result.get("status") != "done":
        return f"Heart-rate recovery not measured: {REASON_TEXT.get(result.get('reason'), 'cancelled')}"
    text = (
        f"Heart-rate recovery: −{result['hrr1']} bpm after 1 min, −{result['hrr2']} after 2 min "
        f"(from {result['hr_stop']} bpm)"
    )
    if result.get("grade"):
        text += f", {result['grade']}"
        if "vs_usual" in result:
            text += f" ({result['vs_usual']:+d} vs your usual {result['usual']})"
    else:
        text += f", not graded: {REASON_TEXT.get(result.get('reason'), '')}"
    return text

"""Calories burned, estimated two independent ways and combined.

From work: the console's power, added up second by second, is the mechanical work
at the pedals. The body turns roughly 20–25 % of the food energy it burns into such
work (gross efficiency), so calories = work / efficiency.

From heart rate: Keytel et al., J Sports Sci 2005 (model without VO2max), from heart
rate, weight, age and sex. Made for real exercise; at low heart rates it is rough.

Both count everything burned during the session, resting metabolism included. Their
errors have different causes, so the average of the two is the best single value.
"""

from __future__ import annotations

from typing import Any

KJ_PER_KCAL = 4.184
DEFAULT_EFFICIENCY = 22  # %
# kJ/min = a + b·HR + c·weight(kg) + d·age(years)
KEYTEL = {
    "male": (-55.0969, 0.6309, 0.1988, 0.2017),
    "female": (-20.4022, 0.4472, -0.1263, 0.074),
}
MIN_HR_COVERAGE = 0.5  # share of the session with heart rate needed for that estimate


def keytel_kcal_per_min(hr: float, weight: float, age: float, sex: str) -> float:
    a, b, c, d = KEYTEL[sex]
    return max(a + b * hr + c * weight + d * age, 0.0) / KJ_PER_KCAL


def estimate(samples: list[list], profile: dict[str, Any]) -> dict[str, Any]:
    """Calories from 1-second samples [epoch, elapsed, hr, cadence, power, …, energy at 7].

    profile: weight (kg), age (years), sex ("male"/"female"), efficiency (%); any may be None.
    """
    seconds = len(samples)
    work_j = 0.0
    have_power = False
    hr_kcal = 0.0
    hr_seconds = 0
    weight, age, sex = profile.get("weight"), profile.get("age"), profile.get("sex")
    use_hr = bool(weight and age and sex in KEYTEL)
    for s in samples:
        power = s[4]
        if power is not None:
            have_power = True
            work_j += max(float(power), 0.0)  # one second each
        hr = s[2]
        if use_hr and hr:
            hr_kcal += keytel_kcal_per_min(float(hr), float(weight), float(age), sex) / 60
            hr_seconds += 1
    efficiency = (profile.get("efficiency") or DEFAULT_EFFICIENCY) / 100
    from_work = round(work_j / 1000 / efficiency / KJ_PER_KCAL) if have_power and work_j > 0 else None
    from_hr = None
    if use_hr and seconds and hr_seconds >= MIN_HR_COVERAGE * seconds:
        from_hr = round(hr_kcal * seconds / hr_seconds)  # gaps filled at the session's average rate
    console = [s[7] for s in samples if s[7] is not None]
    from_console = round(max(console)) if console else None
    both = [v for v in (from_work, from_hr) if v is not None]
    best = round(sum(both) / len(both)) if both else from_console
    return {
        "kcal": best,
        "kcal_work": from_work,
        "kcal_hr": from_hr,
        "kcal_console": from_console,
        "work_kj": round(work_j / 1000) if have_power else None,
    }

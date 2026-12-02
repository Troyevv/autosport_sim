"""Low-frequency pit-wall decisions using observed rain, tyre readings and public timing."""

from statistics import median
from .service import PitRequest


def wet_compound(name):
    return name in {"wet", "intermediate"}


def available_set(run, mounted, wet, max_wear=1.0):
    eligible = [
        (item.get("wear", 0), item["serial"])
        for item in run["sets"]
        if item["serial"] != mounted
        and wet_compound(item["compound"]) == wet
        and item.get("wear", 0) < max_wear
        and item["serial"] not in run.get("unavailable_sets", ())
    ]
    return min(eligible)[1] if eligible else None


def pit_wall(run, stage, times, entry, lap):
    remaining = run["deadline"] - lap["at"]
    valid = run["times"]
    pace = median(
        [x["seconds"] for x in run["laps"][-3:] if x["timed"]] or [lap["seconds"]]
    )
    pace = max(20.0, pace)
    order = sorted((min(laps), eid) for eid, laps in times.items() if laps)
    rank = next((i for i, (_, eid) in enumerate(order, 1) if eid == entry), None)
    cut = stage["advance"] or 1
    gap = (order[min(cut, len(order)) - 1][0][0] - min(valid)[0]) / 1e6 if valid else 0
    if rank == 1 and cut == 1 and len(order) > 1:
        gap = (order[1][0][0] - min(valid)[0]) / 1e6
    # Public improvements by several independent cars help distinguish evolving
    # grip from a single driver finding a gap or burning fuel.
    changes = [
        (laps[-2][0] - laps[-1][0]) / 1e6 for laps in times.values() if len(laps) >= 2
    ]
    track_gain = max(0.0, median(changes)) if changes else 0.0
    trend = 0.0
    recent = [item["seconds"] for item in run["laps"] if item["clean"]]
    if len(recent) >= 2:
        trend = recent[-2] - recent[-1]
    banked = rank is not None and rank <= cut and len(order) >= min(cut, len(times))
    comfortable = (
        banked
        and gap > max(0.35, abs(trend), track_gain * remaining / pace)
        and len(valid) >= 2
    )
    fuel_per_lap = max(0.15, lap["fuel_used"])
    fuel_left = lap["fuel"] - 0.5 * fuel_per_lap
    wet = wet_compound(lap["compound"])
    forecast = run["forecast"]["rain_low_mm_h"]
    for tyre in run["sets"]:
        if tyre["serial"] == lap["set"]:
            tyre["wear"] = lap["tyre_wear"]
    fresh = available_set(run, lap["set"], wet, lap["tyre_wear"] - 0.10)
    reason = "improve-position"
    job = None
    if remaining <= 0 or fuel_left < 1.65 * fuel_per_lap:
        reason, job = "time-or-fuel", PitRequest(garage=True)
    elif (
        remaining > 2.4 * pace + 35
        and fresh
        and lap["tyre_wear"] > 0.72
        and not comfortable
    ):
        reason, job = "fresh-tyres", PitRequest(tyres=fresh)
    elif comfortable and (
        remaining < 2 * pace or lap["tyre_wear"] > 0.55 or forecast > 5
    ):
        reason, job = "protect-banked-time", PitRequest(garage=True)
    elif lap["traffic"] > 0.15:
        reason = "make-gap"
    elif max(trend, track_gain) > 0.25 and not lap["wet"]:
        reason = "improving-track"
    elif not valid:
        reason = "bank-first-time"
    run.setdefault("strategy", []).append(
        dict(
            lap=lap["lap"],
            rank=rank,
            margin_s=round(gap, 3),
            field_gain_s=round(track_gain, 3),
            remaining_s=round(remaining),
            reason=reason,
        )
    )
    if job and job.garage:
        run["mode"] = "return"
    return job


def weather_set(run):
    readings = run.get("weather_readings", [])
    if len(readings) < 15:
        return None
    mounted = run["sets"][readings[-1][2]]
    wet = wet_compound(mounted["compound"])
    # Rain can vary by sector. A brief dry patch cannot justify another stop.
    latest = readings[-20:]
    if not wet and sum(mm >= 0.6 for _, mm, _ in latest) >= 15:
        return available_set(run, mounted["serial"], True)
    if wet and len(readings) >= 90 and max(mm for _, mm, _ in readings) < 0.25:
        return available_set(run, mounted["serial"], False)
    return None

"""Freeze the sporting bulletin and meteorological forcing at admission."""

from math import floor
from random import Random

from _race_space import Road


def weather_for(seed, kind, requested, weekend, start_s, length):
    if requested is None:
        # Sessions observe windows on one absolute weekend clock. Overlapping
        # windows see the same moving fronts, including one already overhead.
        rng = Random(f"weather-2025/2/{seed}/{weekend}")
        wind = (rng.uniform(-5.0, 5.0), rng.uniform(-5.0, 5.0))
        fronts = []
        for hour in range(24 * 8):
            if rng.random() >= 0.24:
                continue
            begin = hour * 3600 + rng.uniform(0, 2800)
            end = begin + rng.uniform(600, 5400)
            centre, radius = rng.random(), rng.uniform(0.12, 0.75)
            drift, rate = rng.uniform(-5, 5), rng.uniform(6, 80)
            if end <= start_s:
                continue
            age = max(0.0, start_s - begin)
            fronts.append(
                dict(
                    start_s=max(0.0, begin - start_s),
                    end_s=end - start_s,
                    centre=(centre + age * drift / length) % 1.0,
                    radius=radius,
                    drift_m_s=drift,
                    rain_mm_h=rate,
                )
            )
        requested = dict(wind_x_m_s=wind[0], wind_y_m_s=wind[1], fronts=fronts)
        if kind == "test":
            requested = {}
    return {"wind_x_m_s": 0.0, "wind_y_m_s": 0.0, "fronts": [], **requested}


def bulletin(series, kind, layout, laps, duration_s):
    formula = series in {"f1", "f2", "f3"}
    kart = series.startswith("kart-")
    if laps is None and duration_s is None and kind in {"race", "sprint"}:
        length = layout.track.ribbon(Road.circuit).length
        if series == "wec":
            duration_s = (
                86400
                if layout.info["id"].startswith("circuit-de-la-sarthe:")
                else 21600
            )
        elif series == "dtm":
            duration_s = 3300
        else:
            monaco = layout.info["id"].startswith("circuit-de-monaco:")
            distance = {
                "f1": (100 if kind == "sprint" else 260 if monaco else 305),
                "f2": (120 if kind == "sprint" else 140 if monaco else 170),
                "f3": (100 if kind == "sprint" else 120),
            }.get(series, 30 if kart else 80)
            laps = 1 + floor(distance * 1000 / length)
    if laps is not None and (type(laps) is not int or not 1 <= laps <= 100000):
        raise ValueError("Invalid lap distance")
    if duration_s is not None and not 0 < duration_s <= 172800:
        raise ValueError("Invalid duration")
    return dict(
        id=f"{series}-2025-sporting-v1",
        active=kind != "test",
        sc=not kart,
        vsc=formula or series in {"dtm", "wec"},
        review=formula or series == "wec",
        deadline_laps=3 if formula else 2,
        time_s=5,
        max_suspension_s=0,
        suspend_clock=series != "wec",
        previous_lap_countback=formula,
        max_elapsed_s=(5400 if kind == "sprint" else 10800)
        if series == "f1" and kind in {"race", "sprint"}
        else 0,
        hold_s=10,
        drive_conversion=20 if formula else 30,
        stop_conversion=30 if formula else 40,
        caution_speed=22.222 if not kart else 10,
        distance_laps=laps or 0,
        duration_s=duration_s or 0,
        full_course_yellow=series in {"dtm", "wec"},
        classified_fraction=0.7 if series == "wec" else 0.9 if formula else 0.75,
        must_finish=series == "wec",
        extra_lap=series == "dtm",
        pit_drive_through=series == "wec",
    )

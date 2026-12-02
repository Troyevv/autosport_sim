"""Reduce registered channels and steward signals to bounded, dated lap observations."""

from statistics import mean
from .session import INDEX
from .practice_engineering import feedback


# A private projection at the producer boundary. No car spec, failure draw, true friction,
# perfect racing line or future weather forcing is admitted to engineering analysis.
SENSORS = (
    "tick",
    "distance_m",
    "fl_wear",
    "fr_wear",
    "rl_wear",
    "rr_wear",
    "speed_m_s",
    "steer_rad",
    "ay_m_s2",
    "throttle",
    "brake",
    "fuel_kg",
    "combustion_kw",
    "rpm",
    "fl_surface_c",
    "fr_surface_c",
    "rl_surface_c",
    "rr_surface_c",
    "downforce_n",
    "drs",
    "water_mm",
    "asphalt_c",
    "pit_road",
    "marshal_flag",
    "wake",
    "driver_index",
    "set_index",
)


def capture(rows):
    indices = [INDEX[k] for k in SENSORS]
    return [[row[i] for i in indices] for row in rows]


def observation(samples, event, car, session, brief, setup, disrupted):
    start = event["time_s"] - event["elapsed_s"]
    selected = [
        dict(zip(SENSORS, row, strict=True))
        for row in samples
        if start < row[0] / 50 <= event["time_s"]
    ]
    if not selected:
        return None
    last = selected[-1]
    corners = [r for r in selected if abs(r["ay_m_s2"]) > 3] or selected
    clear = [
        r
        for r in selected
        if r["speed_m_s"] > 35
        and not r["drs"]
        and r["wake"] < 0.05
        and not r["pit_road"]
    ]
    power = [r["combustion_kw"] for r in clear if r["throttle"] > 0.96]
    driver = car["drivers"][int(last["driver_index"])]
    tyres = car["sets"][int(last["set_index"])]
    bins = {"lift_area": {}, "power": {}}
    for r in clear:
        speed_band = str(int(r["speed_m_s"] // 5))
        bins["lift_area"].setdefault(speed_band, []).append(
            r["downforce_n"] / (0.5 * 1.225 * r["speed_m_s"] ** 2)
        )
        if r["throttle"] > 0.96:
            rpm_band = str(int(r["rpm"] // 500))
            bins["power"].setdefault(rpm_band, []).append(r["combustion_kw"])
    report = dict(
        bands={
            channel: {band: mean(values) for band, values in groups.items()}
            for channel, groups in bins.items()
        },
        session=session,
        lap=event["lap"],
        seconds=event["elapsed_s"],
        at=event["time_s"],
        driver=driver,
        compound=tyres["compound"],
        set=tyres["serial"],
        setup=dict(setup),
        manifest=dict(car["manifest"], tyre=tyres["serial"]),
        timed=not disrupted
        and all(
            not r["pit_road"] and r["marshal_flag"] not in (2, 6) for r in selected
        ),
        clean=not disrupted
        and all(not r["pit_road"] and r["marshal_flag"] in (0, 3) for r in selected),
        wet=max(r["water_mm"] for r in selected) > 0.5,
        water=max(r["water_mm"] for r in selected),
        asphalt=mean(r["asphalt_c"] for r in selected),
        fuel=mean(r["fuel_kg"] for r in selected),
        tyre_wear_per_km=1000
        * mean(
            last[k] - selected[0][k]
            for k in ("fl_wear", "fr_wear", "rl_wear", "rr_wear")
        )
        / max(1.0, last["distance_m"] - selected[0]["distance_m"]),
        surface_c=mean(
            last[k]
            for k in ("fl_surface_c", "fr_surface_c", "rl_surface_c", "rr_surface_c")
        ),
        fuel_used=max(0.0, selected[0]["fuel_kg"] - last["fuel_kg"]),
        steering=mean(abs(r["steer_rad"]) for r in corners),
        temp_split=mean(
            (
                r["fl_surface_c"]
                + r["fr_surface_c"]
                - r["rl_surface_c"]
                - r["rr_surface_c"]
            )
            / 2
            for r in corners
        ),
        straight_fraction=mean(
            r["throttle"] > 0.9 and abs(r["ay_m_s2"]) < 2 for r in selected
        ),
        traffic=mean(r["wake"] for r in selected),
        lift_area=mean(
            r["downforce_n"] / (0.5 * 1.225 * r["speed_m_s"] ** 2) for r in clear
        )
        if clear
        else None,
        power=max(power) if power else None,
    )
    report["feedback"] = (
        feedback(brief, driver, report) if driver in brief["crew"] else None
    )
    return report

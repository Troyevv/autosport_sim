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
    "fl_load_n",
    "fr_load_n",
    "rl_load_n",
    "rr_load_n",
    "drs",
    "water_mm",
    "asphalt_c",
    "pit_road",
    "marshal_flag",
    "driver_index",
    "set_index",
    "coolant_c",
    "fl_lock",
    "fr_lock",
    "rl_lock",
    "rr_lock",
)


LOADS = tuple(f"{corner}_load_n" for corner in ("fl", "fr", "rl", "rr"))
CHANNEL_INDEX = tuple(INDEX[k] for k in SENSORS)


def headways(field, length):
    """Only published transponder positions, tick and road status cross team boundaries."""
    positions = {}
    for eid, rows in field.items():
        for row in rows:
            if not row[INDEX["pit_road"]] and not row[INDEX["retired"]]:
                positions.setdefault(row[0], []).append((round(row[INDEX["s_m"]]), eid))
    gaps = {}
    for tick, points in positions.items():
        points.sort()
        for i, (at, eid) in enumerate(points):
            ahead = points[(i + 1) % len(points)][0]
            gaps[tick, eid] = (ahead - at) % length if len(points) > 1 else length
    return gaps


def capture(rows, eid, run, gaps):
    for row in rows:
        values = {k: row[i] for k, i in zip(SENSORS, CHANNEL_INDEX, strict=True)}
        for key in LOADS:
            values[key] = 5 * round(values[key] / 5)
        values["combustion_kw"] = round(values["combustion_kw"])
        values["fuel_kg"] = round(values["fuel_kg"], 1)
        values["water_mm"] = round(values["water_mm"], 1)
        load = sum(values[k] for k in LOADS)
        if (
            load > 0
            and values["speed_m_s"] < 8
            and values["pit_road"]
            and run.get("tare_kg") is None
        ):
            run["tare_kg"] = round(load / 9.80665 - values["fuel_kg"])
        traffic = gaps.get((row[0], eid), 1e6) < max(6.0, 1.25 * values["speed_m_s"])
        yield [*values.values(), traffic]


def observation(
    samples, event, car, session, brief, setup, disrupted, invalidated=None
):
    start = event["time_s"] - event["elapsed_s"]
    selected = [
        dict(
            zip(
                (*SENSORS, "traffic"),
                row
                if len(row) == len(SENSORS) + 1
                else [*row[:-1], None, 0, 0, 0, 0, row[-1]],
                strict=True,
            )
        )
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
        and not r["traffic"]
        and not r["pit_road"]
    ]
    power = [r["combustion_kw"] for r in clear if r["throttle"] > 0.96]
    driver = car["drivers"][int(last["driver_index"])]
    tyres = car["sets"][int(last["set_index"])]
    bins = {"lift_area": {}, "power": {}}
    for r in clear:
        speed_band = str(int(r["speed_m_s"] // 5))
        if car.get("tare_kg") is not None:
            extra_load = sum(r[k] for k in LOADS) - 9.80665 * (
                car["tare_kg"] + r["fuel_kg"]
            )
            bins["lift_area"].setdefault(speed_band, []).append(
                extra_load / (0.5 * 1.225 * r["speed_m_s"] ** 2)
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
        timed=not (disrupted if invalidated is None else invalidated)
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
        coolant=max(
            (r["coolant_c"] for r in selected if r["coolant_c"] is not None),
            default=None,
        ),
        brake_lock=mean(
            (r["fl_lock"] + r["fr_lock"] - r["rl_lock"] - r["rr_lock"]) / 2
            for r in selected
        ),
        tyre_wear=max(last[k] for k in ("fl_wear", "fr_wear", "rl_wear", "rr_wear")),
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
        traffic=mean(r["traffic"] for r in selected),
        lift_area=mean(mean(v) for v in bins["lift_area"].values())
        if bins["lift_area"]
        else None,
        power=max(power) if power else None,
    )
    report["feedback"] = (
        feedback(brief, driver, report) if driver in brief["crew"] else None
    )
    return report

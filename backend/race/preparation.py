"""Career preparation of an event, from the dated staff meeting through timed qualifying."""

from copy import deepcopy
from math import ceil
from typing import Literal

from pydantic import Field
from .. import components, personal_engineering
from ..domain import RuleError
from ..staff_input import Fields, Id
from ..statistics.models import Context as OrganizationContext, Fact, Session as Context
from . import practice_engineering as engineers
from . import practice_timing as timing
from . import qualifying, qualifying_strategy
from .layouts import event_layout, load_layout, VERSION
from .session import Command, PitRequest, Session
from .vehicles import CLASSES


Priority = Literal["pace", "points", "resource", "development", "adaptation", "rival"]


class Meeting(Fields):
    event: Id
    mode: Literal["manual", "recommend", "auto"] = "recommend"


class Decision(Fields):
    event: Id
    entry: Id
    decision: Literal["approve", "reject", "delegate"]
    priority: Priority | None = None
    goal: (
        Literal[
            "qualifying-pace",
            "fuel-consumption",
            "long-run",
            "component-ab",
            "driver-adaptation",
            "tyre-evaluation",
        ]
        | None
    ) = None
    laps: int | None = Field(default=None, ge=1, le=30)
    fuel_kg: float | None = Field(default=None, gt=0, le=250)
    minutes: int | None = Field(default=None, ge=1, le=240)
    mode: Literal["manual", "recommend", "auto"] | None = None
    spare_sets: int | None = Field(default=None, ge=0, le=32)


class Run(Fields):
    event: Id
    seconds: int = Field(default=600, ge=5, le=14400, multiple_of=5)


ORDERS = {
    "practice-briefing": Meeting,
    "practice-programme": Decision,
    "practice-run": Run,
}


def calendar_event(world, event_id, day):
    event = next((e for e in world["events"] if e["id"] == event_id), None)
    if (
        not event
        or not event_layout(event)
        or not event["start"] <= day <= event["end"]
        or event["series"].startswith("kart-")
    ):
        raise RuleError("На эту дату нет игровой сессии этапа.")
    return event


def assignments(state, world, event, roster):
    teams = sorted({world["entries"][e]["org"] for e in roster})
    return {
        r["entry"]: r
        for org in teams
        for r in personal_engineering.briefing(state, world, event, team=org)
    }


def prepare(state, world, event, mode, *, entries=None):
    office = state.setdefault("race_preparation", {})
    if event["id"] in office:
        return office[event["id"]]
    series = event["series"]
    layout = event_layout(event)
    roster = sorted(
        e
        for e, row in world["entries"].items()
        if row["championship"] == series
        and (entries is None or e in entries)
        and (not event.get("org") or event["org"] == row["org"])
    )
    duty = assignments(state, world, event["id"], roster)
    previous = [w for w in office.values() if w["series"] == series and w["history"]]
    rivals = previous[-1]["grids"] if previous else {}
    track = load_layout(layout)
    weather_entry = next(
        (
            eid
            for eid in roster
            if eid in duty and duty[eid]["drivers"] and eligible(state, eid)
        ),
        None,
    )
    forecast = None
    if weather_entry:
        weather_station = Session.for_event(
            state, event["id"], [weather_entry], kind="practice", weekend_start_s=36000
        )
        forecast = weather_station.forecast(0.0, 600.0)
    weekend = dict(
        version=1,
        event=event["id"],
        series=series,
        layout=layout,
        mode=mode,
        stage=0,
        clock=36000,
        schedule=qualifying.schedule(event),
        entries={},
        history=[],
        grids={},
        active=None,
        previous=None,
        locked={},
        log=[],
    )
    own = state["setup"]["org"] if state["setup"]["role"] == "manager" else None
    for eid in roster:
        row = world["entries"][eid]
        if eid not in duty or not duty[eid]["drivers"]:
            continue
        prior = next(
            (
                w["entries"][eid]
                for w in reversed(previous)
                if eid in w["entries"] and w["layout"] == layout
            ),
            {},
        )
        memory = prior.get("memory", {})
        car = world["cars"][row["car"]]
        context = [
            car["id"],
            state.get("car_configurations", {}).get(car["id"], car)["regulation"],
            duty[eid]["drivers"],
            components.mounting(state, eid).get("rear-wing"),
        ]
        applicable = bool(memory) and prior.get("context") == context
        brief = engineers.minutes(
            state,
            world,
            row,
            duty[eid],
            dict(
                layout=layout,
                length_m=track.info["length_m"],
                sectors=track.info["sectors"],
                forecast=forecast,
            ),
            dict(memory, applicable=applicable) if memory else {},
            rivals,
        )
        control = mode if row["org"] == own else "auto"
        plan = (
            engineers.programme(brief, brief["recommended"])
            if control == "auto"
            else None
        )
        weekend["entries"][eid] = dict(
            org=row["org"],
            category=row["category"],
            number=row["number"],
            context=context,
            brief=brief,
            control=control,
            plan=plan,
            setup=dict(approved_setup(prior))
            if applicable
            else dict(engineers.SETUP_DEFAULTS),
            initial_tyre=brief["stock"]["mounted"]["tyre"],
            experiments=list(prior.get("experiments", ())) if applicable else [],
            memory={},
            reserve_kg=CLASSES[row["category"]].tank_kg
            * (len(weekend["schedule"]) + 1),
            tank_kg=0.0,
            reports=[],
            jobs=[],
            correlations=[],
            withdrawal=None,
        )
    if not weekend["entries"]:
        raise RuleError("Нет допущенных экипажей.")
    office[event["id"]] = weekend
    return weekend


def decide(state, weekend, order):
    entry = weekend["entries"].get(order.entry)
    if (
        not entry
        or entry["org"] != state["setup"]["org"]
        or state["setup"]["role"] != "manager"
    ):
        raise RuleError("Программу утверждает менеджер своей команды.", 403)
    if weekend["active"] or weekend["stage"] >= len(weekend["schedule"]):
        raise RuleError("Программу можно изменить между сессиями.")
    if (
        order.decision == "approve"
        and entry["control"] == "manual"
        and not order.priority
    ):
        raise RuleError("Для ручной программы укажите приоритет.")
    priority = order.priority or entry["brief"]["recommended"]
    plan = (
        engineers.programme(entry["brief"], priority, order.goal)
        if order.decision != "reject"
        else None
    )
    if plan:
        if order.fuel_kg and order.fuel_kg > CLASSES[entry["category"]].tank_kg:
            raise RuleError("Топливо превышает вместимость бака.")
        if order.spare_sets is not None:
            plan["tyre_sets"] = plan["tyre_sets"][: order.spare_sets]
        for key in ("laps", "fuel_kg", "minutes"):
            value = getattr(order, key)
            if value is not None:
                plan[key] = value
    entry["plan"] = plan
    if order.mode:
        entry["control"] = order.mode
    if order.decision == "delegate":
        entry["control"] = "auto"
    weekend["log"].append(
        dict(
            entry=order.entry,
            actor=state["player_id"],
            decision=order.decision,
            stage=weekend["stage"],
            priority=priority,
        )
    )


def eligible(state, eid):
    return all(
        components.serviceable(state, iid)
        for iid in components.mounting(state, eid).values()
    )


def approved_setup(row, run=None):
    if "approved" not in row:
        # Older checkpoints only stored the physically fitted settings.
        baseline = None
        if run and run.get("trial"):
            if run.get("decision") != "better":
                baseline = run.get("before")
        else:
            for report in reversed(row["reports"]):
                if not report.get("hypothesis"):
                    continue
                if report["decision"] != "better":
                    baseline = next(
                        (lap for lap in report["laps"] if lap["clean"]), None
                    )
                break
        row["approved"] = dict(baseline["setup"] if baseline else row["setup"])
    return row["approved"]


def open_session(state, world, weekend):
    i = weekend["stage"]
    stage = weekend["schedule"][i]
    stage["bulletin"] = f"{weekend['series']}-2025-qualifying-v1"
    roster = weekend["entries"]
    if any(not entry["plan"] for entry in roster.values()):
        raise RuleError("Требуется утверждённая программа каждой заявки команды.")
    if (
        stage["kind"] in {"test", "practice"}
        and any(r["plan"]["pair"] for r in roster.values())
        and "variant" not in stage
    ):
        # Both specifications share one practice allocation. Reserve a timed garage interval between them.
        half = stage["seconds"] // 2
        stage["seconds"] = half
        stage["variant"] = "a"
        weekend["schedule"].insert(
            i + 1, dict(stage, name=stage["name"] + "-B", variant="b")
        )
    previous = weekend["history"][-1] if weekend["history"] else None
    practice_times = {}
    for heat in weekend["history"]:
        if heat["stage"]["kind"] == "practice":
            for result in heat["order"]:
                practice_times.setdefault(result["entry"], []).extend(result["times"])
    practice_order = [r["entry"] for r in qualifying.classify(practice_times)]
    candidates = qualifying.admitted(
        stage, roster, previous, practice_order=practice_order
    )
    previous_session = (
        Session.resume(weekend["previous"]) if weekend["previous"] else None
    )
    station_water = 0.0
    if previous_session and stage["kind"] == "qualifying":
        probe_entry = next((eid for eid in candidates if eligible(state, eid)), None)
        if probe_entry:
            station = Session.for_event(
                state,
                weekend["event"],
                [probe_entry],
                kind="practice",
                weekend_start_s=weekend["clock"],
                previous_session=previous_session,
            )
            length = load_layout(weekend["layout"]).info["length_m"]
            # Water gauges at timing sectors, rounded to the sensor resolution.
            station_water = max(
                round(station.surface(length * frac, 0)["water_mm"], 1)
                for frac in (0, 0.33, 0.67)
            )
    options, work, starts, release = {}, {}, {}, {}
    team_work = {}
    duties = assignments(state, world, weekend["event"], candidates)

    for eid in candidates:
        row = roster[eid]
        row["withdrawal"] = None
        duty = duties.get(eid)
        if not duty or not duty["drivers"]:
            row["withdrawal"] = "нет доступного пилота"
            continue
        brief = row["brief"]
        chief = components.specialists(state, world, world["entries"][eid]).get(
            "chief-mechanic"
        )
        if (
            duty["engineer"] != brief["engineer"]
            or set(duty["drivers"]) != set(brief["crew"])
            or chief != brief["mechanic"]
        ):
            row["brief"] = engineers.minutes(
                state,
                world,
                world["entries"][eid],
                duty,
                brief["track"],
                row["memory"],
                brief["rivals"],
            )
            row["context"][2] = duty["drivers"]
            row["plan"].update(engineer=duty["engineer"], mechanic=chief)
            weekend["log"].append(
                dict(
                    stage=i, entry=eid, decision="staff-change", actor=duty["engineer"]
                )
            )
        plan = row["plan"]
        approved = approved_setup(row)
        pair = plan["pair"]
        entry = world["entries"][eid]
        mounted = components.mounting(state, eid)
        tyre_pool = set(plan["tyre_sets"]) | {
            row.setdefault("initial_tyre", brief["stock"]["mounted"]["tyre"])
        }
        replacements = {}
        if not eligible(state, eid):
            available = sorted(components.stockroom(state, world, entry))
            for slot, serial in mounted.items():
                if components.serviceable(state, serial):
                    continue
                if eid in weekend["locked"] and slot != "tyre":
                    replacements.clear()
                    break
                same = next(
                    (
                        spare
                        for spare in available
                        if components.spec(state, spare)["id"]
                        == components.spec(state, serial)["id"]
                        and (slot != "tyre" or spare in tyre_pool)
                    ),
                    None,
                )
                if not same:
                    replacements.clear()
                    break
                replacements[slot] = same
        if (
            pair
            and stage.get("variant") == "b"
            and mounted.get(pair["axis"]) == pair["a"]
        ):
            replacements[pair["axis"]] = pair["b"]

        start_compound = None
        if stage["kind"] == "qualifying":
            mounted_set = (components.race_condition(state, mounted["tyre"]) or {}).get(
                "tyres"
            ) or {}
            wear = max((w["wear"] for w in mounted_set.get("tyres", [])), default=0.0)
            wet = station_water >= 0.6
            old_wet = qualifying_strategy.wet_compound(mounted_set.get("compound", ""))
            if wear > 0.7 or wet != old_wet:
                for spare in sorted(
                    tyre_pool & set(components.stockroom(state, world, entry))
                ):
                    rubber = (components.race_condition(state, spare) or {}).get(
                        "tyres"
                    ) or {}
                    spare_wear = max(
                        (w["wear"] for w in rubber.get("tyres", [])), default=0.0
                    )
                    if (
                        rubber
                        and qualifying_strategy.wet_compound(rubber["compound"]) != wet
                    ):
                        continue
                    if spare_wear >= 1.0 or (old_wet == wet and spare_wear >= wear):
                        continue
                    replacements["tyre"] = spare
                    if wet and not rubber:
                        start_compound = "wet"
                    break
        mechanic = row["brief"]["mechanic"]
        if row["setup"] != approved:
            if not mechanic or eid in weekend["locked"]:
                row["withdrawal"] = "невозможно восстановить утверждённые настройки"
                continue
            start = team_work.get(mechanic, 0)
            duration = sum(
                seconds
                for key, seconds in {"wing": 42, "bias": 18, "cooling": 35}.items()
                if row["setup"].get(key, engineers.SETUP_DEFAULTS[key])
                != approved.get(key, engineers.SETUP_DEFAULTS[key])
            )
            if start + duration >= stage["seconds"]:
                row["withdrawal"] = "нет времени на возврат утверждённых настроек"
                continue
            starts[eid], work[eid] = start, start + duration
            team_work[mechanic] = work[eid]
            row["jobs"].append(
                dict(
                    stage=i,
                    status="rollback-before-release",
                    setup=dict(approved),
                    mechanic=mechanic,
                    seconds=duration,
                )
            )
            row["setup"] = dict(approved)
        for slot, serial in replacements.items():
            if not mechanic:
                break
            skill = state["people"][mechanic]["skills"].get("Сборка", 35)
            base_s = {"tyre": 25, "engine": 900, "gearbox": 600}.get(slot, 180)
            duration = ceil(
                base_s
                * (1.5 - skill / 125)
                * (1 + state["people"][mechanic]["fatigue"] / 200)
            )
            start = team_work.get(mechanic, 0)
            limit = (
                stage["seconds"]
                if stage["kind"] == "qualifying"
                else min(stage["seconds"], plan["minutes"] * 60)
            )
            if start + duration >= limit:
                row["jobs"].append(
                    dict(
                        stage=i,
                        status="unavailable",
                        reason="не хватает времени на замену",
                    )
                )
                break
            try:
                components.install(
                    state,
                    world,
                    components.Install(entry=eid, instance=serial),
                    row["org"],
                    programme_tyre=slot == "tyre",
                )
            except RuleError as exc:
                row["jobs"].append(dict(stage=i, status="unavailable", reason=str(exc)))
                break
            starts.setdefault(eid, start)
            work[eid] = start + duration
            team_work[mechanic] = work[eid]
            row["jobs"].append(
                dict(
                    stage=i,
                    status="component-fitted",
                    mechanic=mechanic,
                    seconds=duration,
                    release_s=work[eid],
                    instance=serial,
                    removed=mounted[slot],
                )
            )
        if not eligible(state, eid):
            broken = [
                slot
                for slot, serial in components.mounting(state, eid).items()
                if not components.serviceable(state, serial)
            ]
            row["withdrawal"] = (
                "нет исправного допущенного комплекта ("
                + ", ".join(sorted(broken))
                + ")"
            )
            continue
        target = plan["fuel_kg"]
        if stage["kind"] == "qualifying":
            practice_laps = [
                lap
                for report in row["reports"]
                for lap in report["laps"]
                if lap["clean"]
            ]
            length = row["brief"]["track"]["length_m"]
            pace = min((lap["seconds"] for lap in practice_laps), default=length / 42.0)
            burn = max(
                (lap["fuel_used"] for lap in practice_laps), default=length * 0.00048
            )
            # Include out/in laps, a reserve for traffic, and the actual session window.
            target = min(
                CLASSES[row["category"]].tank_kg,
                max(3 * burn, (stage["seconds"] / pace + 2) * burn * 1.12),
            )
            tyre = components.mounting(state, eid)["tyre"]
            tyre_data = (components.race_condition(state, tyre) or {}).get(
                "tyres"
            ) or {}
            on_wets = qualifying_strategy.wet_compound(
                start_compound or tyre_data.get("compound", "")
            )
            if not on_wets and station_water >= 0.6:
                release[eid] = min(
                    max(0, stage["seconds"] - 3 * pace), pace * min(2, station_water)
                )
        # Fuel left in the cell is retained. Emptying the tank returns the excess to team stock.
        fuel = min(target, row["reserve_kg"] + row["tank_kg"])
        if fuel < 0.5:
            row["withdrawal"] = "исчерпан запас топлива"
            continue
        row["reserve_kg"] += row["tank_kg"] - fuel
        row["tank_kg"] = fuel
        crew = row["context"][2]
        driver = (
            crew[(i - int(stage.get("variant") == "b")) % len(crew)]
            if stage["kind"] != "qualifying"
            else crew[0]
        )
        if row["category"] == "LMGT3" and stage["kind"] == "qualifying":
            if stage["name"].endswith(("-Q", "-Hyperpole")):
                bronze = next(
                    (
                        pid
                        for pid in crew
                        if row["brief"]["crew"][pid]["grade"] == "bronze"
                    ),
                    None,
                )
                if not bronze:
                    row["withdrawal"] = "нет допущенного пилота Bronze"
                    row["reserve_kg"] += fuel
                    row["tank_kg"] = 0.0
                    continue
                driver = bronze
        if stage["name"].endswith(("-H1", "-H2")):
            driver = crew[1 % len(crew)] if stage["name"].endswith("-H1") else crew[0]
            if stage["name"].endswith("-H2") and len(crew) < 2:
                row["withdrawal"] = "для H2 требуется смена пилота"
                continue
        nominations = {}
        if (
            plan["goal"] == "tyre-evaluation"
            and plan["tyre_sets"]
            and stage["kind"] != "qualifying"
        ):
            # Nominate an unused serial; the existing compound is binding after its first outing.
            from .vehicles import compounds

            choices = compounds(row["category"])
            available = components.stockroom(state, world, world["entries"][eid])
            for serial in plan["tyre_sets"]:
                if serial in available and not components.race_condition(state, serial):
                    nominations[serial] = (
                        "C4"
                        if "C4" in choices
                        else "soft"
                        if "soft" in choices
                        else "slick"
                    )
                    break
        options[eid] = dict(
            spare_compounds=nominations,
            setup=row["setup"],
            driver=driver,
            fuel=fuel,
            allowed_spares=sorted(tyre_pool),
        )
        if start_compound and components.mounting(state, eid)[
            "tyre"
        ] == replacements.get("tyre"):
            options[eid]["compound"] = start_compound
        if eid in work:
            options[eid]["fitting_window"] = [starts[eid], work[eid]]
    stage["withdrawals"] = {
        eid: roster[eid]["withdrawal"] for eid in candidates if eid not in options
    }
    if not options:
        review = qualifying.admission_review(stage, [], False)
        weekend["history"].append(
            dict(
                stage=dict(stage),
                order=[],
                status="no-runners",
                admission_review=review,
                stewards=qualifying.stewards(stage, review, roster, {}),
            )
        )
        weekend["stage"] += 1
        weekend["grids"] = qualifying.published_grids(
            weekend["series"], weekend["history"], weekend["schedule"][i + 1 :]
        )
        weekend["clock"] += stage["seconds"]
        return None
    session_id = f"{weekend['event']}/{stage['name']}"
    session = Session.for_event(
        state,
        weekend["event"],
        list(options),
        kind=stage["kind"],
        options=options,
        session_id=session_id,
        weekend_start_s=weekend["clock"],
        pit_release=True,
        release_delays={
            eid: max(work.get(eid, 0), release.get(eid, 0)) for eid in options
        },
        previous_session=previous_session,
    )
    weekend["previous"] = None
    forecast = session.forecast(0.0, min(900.0, stage["seconds"]))
    runs = {}
    for car in session._config["field"]:
        eid = car["entry"]
        row = roster[eid]

        runs[eid] = dict(
            mode="baseline",
            deadline=stage["seconds"],
            samples=[],
            last_disruption=-1.0,
            pit=True,
            laps=[],
            times=[],
            before=None,
            trial=None,
            tyre_trial=None,
            decision=None,
            set=car["tyre_set"],
            forecast=forecast,
            drivers=[d["id"] for d in car["crew"]],
            sets=[
                dict(
                    serial=s["serial"],
                    compound=s["compound"],
                    wear=round(max(w["wear"] for w in s["tyres"]), 2),
                )
                for s in car["service"]["sets"]
            ],
            manifest={k: v["instance"] for k, v in car["components"].items()},
        )
    weekend["active"] = dict(id=session_id, runs=runs, tick=0, checkpoint=None)
    return session


def classify_lap(row, run, obs, stage, second, field, eid):
    plan = row["plan"]
    if obs["at"] - obs["seconds"] >= run["deadline"]:
        obs.update(timed=False, invalid_reason="session-ended")
    if obs["timed"]:
        run["times"].append([round(obs["seconds"] * 1e6), round(obs["at"] * 1e6)])
    run["laps"].append(obs)
    if run["mode"] not in {"baseline", "verify"}:
        return None
    if stage["kind"] == "qualifying":
        return qualifying_strategy.pit_wall(
            run,
            stage,
            {entry: other["times"] for entry, other in field.items()},
            eid,
            obs,
        )
    if not obs["clean"]:
        if (
            obs["wet"]
            and not run["trial"]
            and plan["goal"] != "tyre-evaluation"
            and not qualifying_strategy.wet_compound(obs["compound"])
        ):
            run.update(mode="return", decision="rain-interrupted")
            return PitRequest(garage=True)
        return None
    if run["mode"] == "verify" and run["tyre_trial"]:
        run.update(mode="return", decision="tyre-series-complete")
        return PitRequest(garage=True)
    if run["mode"] == "verify":
        verdict = engineers.verify_setup(run["before"], obs, run["laps"])
        if (
            verdict in {"inconclusive", "unresolved"}
            and not run.get("rechecked")
            and not obs["wet"]
            and second + 2 * obs["seconds"]
            < min(stage["seconds"], plan["minutes"] * 60)
        ):
            run["rechecked"] = True
            return None
        run["decision"] = verdict
        prior = run["before"]
        axis = next(
            (
                axis
                for axis, value in run["trial"].items()
                if value != prior["setup"].get(axis, engineers.SETUP_DEFAULTS[axis])
            ),
            None,
        )
        if axis:
            row.setdefault("experiments", []).append(
                dict(
                    session=obs["session"],
                    axis=axis,
                    driver=obs["driver"],
                    compound=obs["compound"],
                    verdict=verdict,
                    manifest={k: v for k, v in obs["manifest"].items() if k != "tyre"},
                    delta_s=round(obs["seconds"] - prior["seconds"], 4),
                    **{
                        "from": prior["setup"].get(
                            axis, engineers.SETUP_DEFAULTS[axis]
                        ),
                        "to": run["trial"][axis],
                    },
                )
            )
        if verdict != "better":
            run["mode"] = "rollback"
            return PitRequest(
                **{
                    key: prior["setup"].get(key, default)
                    for key, default in engineers.SETUP_DEFAULTS.items()
                    if row["setup"].get(key, default)
                    != prior["setup"].get(key, default)
                },
                garage=True,
            )
        row["approved"] = dict(row["setup"])
        run["mode"] = "return"
        return PitRequest(garage=True, repair=stage["kind"] != "qualifying")
    if sum(lap["clean"] for lap in run["laps"]) < plan["laps"]:
        return None
    if plan["goal"] == "tyre-evaluation":
        spare = next(
            (
                item
                for item in run["sets"]
                if item["serial"] in plan["tyre_sets"]
                and item["serial"] != obs["set"]
                and ((item["compound"] in {"intermediate", "wet"}) == obs["wet"])
            ),
            None,
        )
        if spare and second + 2 * obs["seconds"] < min(
            stage["seconds"], plan["minutes"] * 60
        ):
            run.update(mode="fitting", before=obs, tyre_trial=spare["serial"])
            return PitRequest(tyres=spare["serial"])
        run.update(
            mode="return", decision="tyre-allocation" if not spare else "time-limit"
        )
        return PitRequest(garage=True)
    trial = engineers.hypothesis(
        row["brief"], row["setup"], obs, plan, row.get("experiments", ())
    )
    if (
        obs["wet"]
        or second + 2 * obs["seconds"] + 65
        > min(stage["seconds"], plan["minutes"] * 60)
        or plan["pair"]
        or not trial
    ):
        run["mode"] = "return"
        run["decision"] = "rain-interrupted" if obs["wet"] else "baseline-only"
        return PitRequest(garage=True, repair=stage["kind"] != "qualifying")
    run.update(before=obs, trial=trial, mode="fitting")
    return PitRequest(
        **{
            axis: value
            for axis, value in trial.items()
            if value != row["setup"].get(axis, engineers.SETUP_DEFAULTS[axis])
        },
    )


def consume(weekend, session, batch, tick):
    active = weekend["active"]
    stage = weekend["schedule"][weekend["stage"]]
    runs = active["runs"]
    gaps = timing.headways(
        batch["rows"], load_layout(weekend["layout"]).info["length_m"]
    )
    for eid, rows in batch["rows"].items():
        # At most the last lap is required. Retired and parked entries stop sampling.
        if runs[eid]["mode"] != "done":
            samples = runs[eid]["samples"]
            captured = list(timing.capture(rows, eid, runs[eid], gaps))
            samples.extend(captured)
            run = runs[eid]
            readings = run.setdefault("weather_readings", [])
            for values in captured:
                m = dict(zip(timing.SENSORS, values))
                if not m["pit_road"]:
                    readings.append(
                        [int(m["tick"]), m["water_mm"], int(m["set_index"])]
                    )
            del readings[:-120]
            del samples[:-900]
    orders = []
    for e in batch["events"]:
        eid = e["entry"]
        run, row = runs[eid], weekend["entries"][eid]
        kind = e["kind"]
        if kind in {"pit-entry", "pit-exit", "contact", "retirement"} or (
            kind == "investigation" and e["cause"] == "track-limits"
        ):
            run["last_disruption"] = e["time_s"]
        invalid = None
        if kind in {"pit-entry", "pit-exit", "retirement"}:
            invalid = kind
        elif kind == "entry-flag" and e["cause"] in {"red", "double-yellow", "black"}:
            invalid = e["cause"]
        elif (
            kind == "investigation"
            and e["cause"] == "track-limits"
            and not e["measurements"].get("forced_off")
        ):
            invalid = "track-limits"
        if invalid:
            run["invalidation"] = [e["time_s"], invalid]
        if kind == "retirement":
            run["retirement"] = e["cause"] or e["other"]
        if kind == "tyre-change":
            run.pop("requested_set", None)
            run["weather_readings"] = []
        if kind == "pit-request-rejected" and run.get("requested_set"):
            run.setdefault("unavailable_sets", []).append(run.pop("requested_set"))
        if kind == "pit-entry":
            run["pit"] = True
        elif kind == "pit-exit":
            run["pit"] = False
            if stage["kind"] == "qualifying":
                weekend["locked"].setdefault(
                    eid, dict(setup=dict(row["setup"]), mounted=dict(run["manifest"]))
                )
        elif kind == "tyre-change" and run["tyre_trial"] and run["mode"] == "fitting":
            run["mode"] = "verify"
        elif kind == "setup-fitted":
            row["setup"].update(e["measurements"])
            row["jobs"].append(
                dict(
                    stage=weekend["stage"],
                    at=e["time_s"],
                    setup=dict(row["setup"]),
                    engineer=row["brief"]["engineer"],
                    mechanic=row["brief"]["mechanic"],
                    status=run["mode"],
                )
            )
            if run["mode"] == "fitting":
                run["mode"] = "verify"
        elif kind in {"garage-in", "retirement"}:
            run.update(mode="done", samples=[])
        elif kind == "pit-request-rejected" and run["mode"] in {
            "return",
            "fitting",
            "rollback",
        }:
            run["mode"] = "verify" if run["before"] else "baseline"
        elif kind == "lap" and run["mode"] != "done":
            start = e["time_s"] - e["elapsed_s"]
            obs = timing.observation(
                run["samples"],
                e,
                run,
                active["id"],
                row["brief"],
                row["setup"],
                run["pit"] or run["last_disruption"] >= start,
                run["pit"] or run.get("invalidation", [-1, None])[0] > start,
            )
            run["samples"] = [r for r in run["samples"] if r[0] / 50 > e["time_s"]]
            if obs:
                if stage["kind"] == "qualifying":
                    run["forecast"] = session.forecast(
                        0, min(300, max(0, run["deadline"] - obs["at"]))
                    )
                if not obs["timed"]:
                    stamp, reason = run.get("invalidation", [-1, None])
                    obs["invalid_reason"] = reason if stamp > start else "pit-or-flag"
                job = classify_lap(row, run, obs, stage, tick / 50, runs, eid)
                if job:
                    if job.tyres:
                        run["requested_set"] = job.tyres
                    orders.append((tick, eid, Command(service=job)))
                elif (
                    stage["kind"] == "qualifying"
                    and run["mode"] == "baseline"
                    and run.get("strategy")
                ):
                    if run["strategy"][-1]["reason"] == "make-gap":
                        run.update(lifting=True, lift_until=tick + 400)
                        orders.append((tick, eid, Command(load_limit=0.62)))
    ordered = {eid for _, eid, _ in orders}
    for eid, run in runs.items():
        row = weekend["entries"][eid]
        if (
            eid not in ordered
            and run.get("lift_until", 0) <= tick
            and run.get("lifting")
        ):
            orders.append((tick, eid, Command()))
            run["lifting"] = False
            ordered.add(eid)
        if (
            eid not in ordered
            and run["mode"] in {"baseline", "verify"}
            and not run["pit"]
            and not run.get("requested_set")
        ):
            serial = qualifying_strategy.weather_set(run)
            if serial:
                orders.append((tick, eid, Command(service=PitRequest(tyres=serial))))
                run["requested_set"] = serial
                ordered.add(eid)
        if (
            stage["kind"] != "qualifying"
            and tick >= row["plan"]["minutes"] * 3000
            and run["mode"] in {"baseline", "verify"}
            and eid not in ordered
            and not run["pit"]
        ):
            run.update(mode="return", decision="time-limit")
            orders.append(
                (tick, eid, Command(service=PitRequest(garage=True, repair=True)))
            )
    if orders:
        session.schedule(orders)


def contexts_for(world, session):
    cfg = session._config
    return {
        c["entry"]: Context(
            org=c["org"],
            org_name=world["organizations"][c["org"]]["name"],
            series=c["series"],
            season=c["configuration"]["season"],
            regulation=cfg["sporting_rules"]["id"],
            technical_regulation=c["configuration"]["regulation"],
            round=cfg["weekend_id"],
            session=cfg["session_id"],
            session_kind=cfg["kind"],
            track=cfg["layout_id"].split(":")[0],
            layout=cfg["layout_id"],
            layout_version=VERSION,
            entry=c["entry"],
            car=c["car"],
        )
        for c in cfg["field"]
    }


def close_session(state, world, weekend, session, ctx, facts):
    active, stage = weekend["active"], weekend["schedule"][weekend["stage"]]
    cp = session.checkpoint()
    session.apply_service(state, active["id"])
    order = qualifying.classify(
        {eid: run["times"] for eid, run in active["runs"].items()}
    )
    for eid, run in active["runs"].items():
        row = weekend["entries"][eid]
        last = cp["native"]["states"][eid]
        row["tank_kg"] = last["fuel"]
        row["handover"] = dict(
            at_s=cp["config"]["weekend_start_s"] + cp["native"]["tick"] / 50,
            energy=last["energy"],
            coolant=last["coolant"],
        )
        clean = [r for r in run["laps"] if r["clean"]]
        report = dict(
            session=active["id"],
            variant=stage.get("variant"),
            laps=run["laps"],
            forecast=run["forecast"],
            decision=run["decision"]
            or (
                "unverified"
                if run["trial"]
                else "observed"
                if clean
                else "no-clean-lap"
            ),
            hypothesis=run["trial"],
            engineer=row["brief"]["engineer"],
            plan=deepcopy(row["plan"]),
            strategy=run.get("strategy", []),
            retirement=run.get("retirement"),
            approved=dict(row.get("approved", row["setup"])),
        )
        if clean:
            row["memory"] = dict(
                session=active["id"],
                driver=clean[-1]["driver"],
                seconds=clean[-1]["seconds"],
                setup=dict(row.get("approved", row["setup"])),
                decision=report["decision"],
            )
        if (
            stage.get("variant") == "b"
            and row["plan"]["pair"]
            and row["reports"]
            and run["laps"]
        ):
            previous_laps = row["reports"][-1]["laps"]
            if previous_laps:
                for pair in row["brief"]["lab"]:
                    if pair["b"] == row["plan"]["pair"]["b"]:
                        before, observation, result = engineers.matched_test(
                            pair, previous_laps, run["laps"]
                        )
                        row["correlations"].append(result)
                        reference = f"{active['id']}/{eid}/{pair['report']}"
                        unit = {"lift_area_m2": "m2", "power_kw": "kW"}.get(
                            pair["metric"], pair["metric"].rsplit("_", 1)[-1]
                        )
                        measure = dict(quantity=pair["metric"], unit=unit)
                        facts.append(
                            Fact(
                                version=1,
                                day=state["date"],
                                access="technical",
                                data=dict(
                                    kind="track-comparison",
                                    source_id=reference,
                                    context=ctx[eid],
                                    laboratory_report=pair["report"],
                                    method=pair["method"],
                                    metric=pair["metric"],
                                    baseline_instance=before["manifest"][pair["axis"]],
                                    candidate_instance=observation["manifest"][
                                        pair["axis"]
                                    ],
                                    baseline_drawing=pair["drawing_a"],
                                    candidate_drawing=components.spec(
                                        state, observation["manifest"][pair["axis"]]
                                    )["id"],
                                    baseline_session=before["session"],
                                    baseline_lap=before["lap"],
                                    candidate_lap=observation["lap"],
                                    measured_difference=dict(
                                        measure, value=result["observed"]
                                    )
                                    if "observed" in result
                                    else None,
                                ),
                            )
                        )
                        facts.append(
                            Fact(
                                version=1,
                                day=state["date"],
                                access="estimate",
                                data=dict(
                                    kind="estimate",
                                    source_id=reference,
                                    context=ctx[eid].model_dump(
                                        include=set(OrganizationContext.model_fields)
                                    ),
                                    **measure,
                                    low=pair["predicted"] - pair["uncertainty"],
                                    high=pair["predicted"] + pair["uncertainty"],
                                ),
                            )
                        )
        if clean and row["brief"]["engineer"]:
            from ..council.observations import Observation, receive

            lap = clean[-1]
            serial = lap["manifest"]["engine"]
            common = dict(
                org=row["org"],
                entry=eid,
                session=active["id"],
                day=state["date"],
                instance=serial,
                specification=components.spec(state, serial)["id"],
                session_kind=stage["kind"],
            )
            if lap["power"] is not None:
                receive(
                    state,
                    world,
                    Observation(
                        **common,
                        reference=f"{active['id']}/{eid}/power",
                        kind="track-measurement",
                        author=row["brief"]["engineer"],
                        observation="Пиковая измеренная мощность",
                        channel="power",
                        value=lap["power"],
                        unit="kW",
                        uncertainty=0.025 * lap["power"],
                        conditions=f"круг {lap['lap']}, вода {lap['water']:.2f} мм",
                    ),
                )
            receive(
                state,
                world,
                Observation(
                    **common,
                    reference=f"{active['id']}/{eid}/feedback",
                    kind="driver-feedback",
                    author=lap["driver"],
                    observation=f"Отклонение баланса {lap['feedback']['balance']:+.2f}",
                ),
            )
        row["reports"].append(report)
        if stage["kind"] != "qualifying":
            new_priority = None
            if report["decision"] in {"inconclusive", "rain-interrupted"}:
                new_priority = "adaptation"
            elif report["decision"] == "worse":
                new_priority = "points"
            elif stage.get("variant") == "b":
                new_priority = "pace"
            if (
                new_priority
                and new_priority != row["plan"]["priority"]
                and stage.get("variant") != "a"
            ):
                row["brief"]["recommended"] = new_priority
                report["recommendation"] = new_priority
                if row["control"] == "auto":
                    updated = engineers.programme(row["brief"], new_priority)
                    for key in ("fuel_kg", "minutes"):
                        updated[key] = min(updated[key], row["plan"][key])
                    updated["tyre_sets"] = row["plan"]["tyre_sets"]
                    row["plan"] = updated
        for code, measures in [
            (
                "programme/"
                + report["plan"]["priority"]
                + "/"
                + report["plan"]["goal"],
                {
                    "planned_laps": report["plan"]["laps"],
                    "fuel_kg": report["plan"]["fuel_kg"],
                },
            ),
            (
                "debrief/" + report["decision"],
                dict(valid_laps=len(clean), **row["setup"]),
            ),
        ]:
            facts.append(
                Fact(
                    version=1,
                    day=state["date"],
                    access="internal",
                    data=dict(
                        kind="strategy",
                        context=ctx[eid],
                        at_us=active["tick"] * 20000,
                        source_id=f"{active['id']}/{eid}/{code}",
                        code=code,
                        measurements=[
                            dict(
                                quantity=k,
                                unit="kg" if k == "fuel_kg" else "1",
                                value=v,
                            )
                            for k, v in measures.items()
                        ],
                    ),
                )
            )
    facts.extend(session.component_facts(ctx))
    if stage["kind"] == "qualifying":
        for place, item in enumerate(order, 1):
            eid = item["entry"]
            facts.append(
                Fact(
                    version=1,
                    day=state["date"],
                    access="public",
                    data=dict(
                        kind="entry-result",
                        context=ctx[eid],
                        place=place if item["times"] else None,
                        status="classified" if item["times"] else "no-time",
                        crew=[active["runs"][eid]["drivers"][0]],
                        sporting_regulation=stage["bulletin"],
                        completed_laps=len(item["times"]),
                        adjusted_us=item["times"][0][0] if item["times"] else None,
                    ),
                )
            )
    wet = any(lap["wet"] for run in active["runs"].values() for lap in run["laps"])
    review = qualifying.admission_review(stage, order, wet)
    decisions = qualifying.stewards(stage, review, weekend["entries"], active["runs"])
    weekend["history"].append(
        dict(
            stage=dict(stage), order=order, admission_review=review, stewards=decisions
        )
    )
    weekend["grids"] = qualifying.published_grids(
        weekend["series"],
        weekend["history"],
        weekend["schedule"][weekend["stage"] + 1 :],
    )
    weekend.update(
        previous=cp,
        active=None,
        clock=weekend["clock"] + max(stage["seconds"], ceil(active["tick"] / 50)) + 300,
        stage=weekend["stage"] + 1,
    )


def run_session(state, world, weekend, seconds, *, recorder=None):
    if weekend["stage"] >= len(weekend["schedule"]):
        raise RuleError("Подготовка этапа завершена.")
    active = weekend["active"]
    session = (
        Session.resume(active["checkpoint"])
        if active
        else open_session(state, world, weekend)
    )
    if not session:
        return []
    active = weekend["active"]
    for eid, run in active["runs"].items():
        approved_setup(weekend["entries"][eid], run)
    ctx = contexts_for(world, session)
    stage = weekend["schedule"][weekend["stage"]]
    facts = []
    for _ in range(seconds // 5):
        batch = session.advance(250, sample_every=recorder.stride if recorder else 50)
        if recorder:
            recorder.collect(session, ctx, batch)
            batch["rows"] = {
                eid: [r for r in rows if int(r[0]) % 50 == 0]
                for eid, rows in batch["rows"].items()
            }
        active["tick"] += 250
        if stage["kind"] == "qualifying":
            clock = session.race_control()["race_clock_s"]
            for run in active["runs"].values():
                run["deadline"] = stage["seconds"] + active["tick"] / 50 - clock
        consume(weekend, session, batch, active["tick"])
        facts.extend(session.event_facts(batch, ctx))
        elapsed = active["tick"] / 50
        limit = max(r["deadline"] for r in active["runs"].values())
        # In qualifying a lap begun before the signal can still count.
        overtime = stage["kind"] == "qualifying" and any(
            r["mode"] != "done"
            and (not r["laps"] or r["laps"][-1]["at"] < r["deadline"])
            for r in active["runs"].values()
        )
        if (
            all(r["mode"] == "done" for r in active["runs"].values())
            or elapsed >= limit
            and (not overtime or elapsed >= limit + 600)
        ):
            close_session(state, world, weekend, session, ctx, facts)
            break
    else:
        active["checkpoint"] = session.checkpoint()
    if recorder:
        recorder.collect(session, ctx, {"rows": {}}, flush=True)
    return facts


def command(state, world, action, payload, *, recorder=None):
    order = ORDERS[action].model_validate(payload)
    event = calendar_event(world, order.event, state["date"])
    if action == "practice-briefing":
        own = state["setup"]
        if own["role"] != "manager" and order.mode != "auto":
            raise RuleError("Оперативными программами управляет менеджер.", 403)
        prepare(state, world, event, order.mode)
        return []
    weekend = state.get("race_preparation", {}).get(order.event)
    if not weekend:
        raise RuleError("Сначала проведите брифинг этапа.")
    if action == "practice-programme":
        decide(state, weekend, order)
        return []
    return run_session(state, world, weekend, order.seconds, recorder=recorder)


def view(state, event):
    weekend = state.get("race_preparation", {}).get(event)
    if not weekend:
        return None
    own = state["setup"]["org"]
    return dict(
        event=event,
        stage=weekend["stage"],
        schedule=weekend["schedule"],
        grids=weekend["grids"],
        steward_decisions={
            heat["stage"]["name"]: heat["stewards"]
            for heat in weekend["history"]
            if heat.get("stewards")
        },
        admission_reviews={
            heat["stage"]["name"]: heat["admission_review"]
            for heat in weekend["history"]
            if heat.get("admission_review")
        },
        tick=(weekend["active"] or {}).get("tick"),
        entries={
            eid: row for eid, row in weekend["entries"].items() if row["org"] == own
        },
        parc_ferme=sorted(weekend["locked"]),
    )

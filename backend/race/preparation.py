"""Career preparation of an event, from the dated staff meeting through timed qualifying."""

from copy import deepcopy
from math import ceil
from typing import Literal

from pydantic import Field
from .. import components, personal_engineering
from ..domain import RuleError
from ..staff_input import Fields, Id
from ..statistics.models import Fact, Session as Context
from . import practice_engineering as engineers
from . import practice_timing as timing
from . import qualifying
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
    laps: int | None = Field(default=None, ge=1, le=30)
    fuel_kg: float | None = Field(default=None, gt=0, le=250)
    minutes: int | None = Field(default=None, ge=1, le=240)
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
    teams = sorted({world["entries"][e]["org"] for e in roster})
    duty = {
        r["entry"]: r
        for org in teams
        for r in personal_engineering.briefing(state, world, event["id"], team=org)
    }
    previous = [w for w in office.values() if w["series"] == series and w["history"]]
    rivals = previous[-1]["grids"] if previous else {}
    track = load_layout(layout)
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
            context=context,
            brief=brief,
            control=control,
            plan=plan,
            setup=dict(prior["setup"]) if applicable else dict(wing=1.0, bias=0.57),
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
        engineers.programme(entry["brief"], priority)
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
    candidates = qualifying.admitted(stage, roster, previous)
    options, work = {}, {}
    for eid in candidates:
        row = roster[eid]
        if not eligible(state, eid):
            row["withdrawal"] = "нет исправного допущенного комплекта"
            continue
        plan = row["plan"]
        pair = plan["pair"]
        if (
            pair
            and stage.get("variant") == "b"
            and components.mounting(state, eid).get(pair["axis"]) == pair["a"]
        ):
            # Use the dated installation authority, allocation and stock rules of the team.
            try:
                components.install(
                    state,
                    world,
                    components.Install(entry=eid, instance=pair["b"]),
                    row["org"],
                )
            except RuleError as exc:
                row["jobs"].append(dict(stage=i, status="unavailable", reason=str(exc)))
            else:
                mechanic = row["brief"]["mechanic"]
                skill = state["people"][mechanic]["skills"].get("Сборка", 35)
                work[eid] = ceil(180 * (1.5 - skill / 125))
                row["jobs"].append(
                    dict(
                        stage=i,
                        status="component-fitted",
                        mechanic=mechanic,
                        seconds=work[eid],
                        instance=pair["b"],
                        removed=pair["a"],
                    )
                )
        target = (
            plan["fuel_kg"]
            if stage["kind"] != "qualifying"
            else 0.24 * CLASSES[row["category"]].tank_kg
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
        options[eid] = dict(
            setup=row["setup"],
            driver=driver,
            fuel=fuel,
            allowed_spares=plan["tyre_sets"],
        )
    if not options:
        weekend["history"].append(
            dict(stage=dict(stage), order=[], status="no-runners")
        )
        weekend["stage"] += 1
        weekend["grids"] = qualifying.grids(weekend["series"], weekend["history"])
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
        release_delays=work,
        previous_session=Session.resume(weekend["previous"])
        if weekend["previous"]
        else None,
    )
    weekend["previous"] = None
    forecast = session.forecast(0.0, min(900.0, stage["seconds"]))
    runs = {}
    for car in session._config["field"]:
        eid = car["entry"]
        row = roster[eid]
        if stage["kind"] == "qualifying":
            weekend["locked"][eid] = dict(
                setup=dict(row["setup"]), mounted=components.mounting(state, eid).copy()
            )
        runs[eid] = dict(
            mode="baseline",
            samples=[],
            last_disruption=-1.0,
            pit=False,
            laps=[],
            times=[],
            before=None,
            trial=None,
            decision=None,
            set=car["tyre_set"],
            forecast=forecast,
            drivers=[d["id"] for d in car["crew"]],
            sets=[
                dict(serial=s["serial"], compound=s["compound"])
                for s in car["service"]["sets"]
            ],
            manifest={k: v["instance"] for k, v in car["components"].items()},
        )
    weekend["active"] = dict(id=session_id, runs=runs, tick=0, checkpoint=None)
    return session


def classify_lap(row, run, obs, stage, second):
    plan = row["plan"]
    if obs["timed"] and obs["at"] - obs["seconds"] < stage["seconds"]:
        run["times"].append([round(obs["seconds"] * 1e6), round(obs["at"] * 1e6)])
    run["laps"].append(obs)
    if run["mode"] not in {"baseline", "verify"}:
        return None
    if stage["kind"] == "qualifying":
        if len(run["times"]) >= 2 or second >= stage["seconds"]:
            run["mode"] = "return"
            return PitRequest(garage=True, repair=stage["kind"] != "qualifying")
        return None
    if not obs["clean"]:
        return None
    if run["mode"] == "verify":
        verdict = engineers.compare(run["before"], obs)
        run["decision"] = verdict
        if verdict == "worse":
            run["mode"] = "rollback"
            return PitRequest(
                wing=run["before"]["setup"]["wing"],
                bias=run["before"]["setup"]["bias"],
                garage=True,
            )
        run["mode"] = "return"
        return PitRequest(garage=True, repair=stage["kind"] != "qualifying")
    if sum(lap["clean"] for lap in run["laps"]) < plan["laps"]:
        return None
    trial = engineers.hypothesis(row["brief"], row["setup"], obs, plan)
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
        repair=True,
        wing=trial["wing"] if trial["wing"] != row["setup"]["wing"] else 0,
        bias=trial["bias"] if trial["bias"] != row["setup"]["bias"] else 0,
    )


def consume(weekend, session, batch, tick):
    active = weekend["active"]
    stage = weekend["schedule"][weekend["stage"]]
    runs = active["runs"]
    for eid, rows in batch["rows"].items():
        # At most the last lap is required. Retired and parked entries stop sampling.
        if runs[eid]["mode"] != "done":
            samples = runs[eid]["samples"]
            samples.extend(timing.capture(rows))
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
        if kind == "pit-entry":
            run["pit"] = True
        elif kind == "pit-exit":
            run["pit"] = False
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
            )
            run["samples"] = [r for r in run["samples"] if r[0] / 50 > e["time_s"]]
            if obs:
                job = classify_lap(row, run, obs, stage, tick / 50)
                if job:
                    orders.append((tick, eid, Command(service=job)))
    ordered = {eid for _, eid, _ in orders}
    for eid, run in runs.items():
        row = weekend["entries"][eid]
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
            regulation=c["configuration"]["regulation"],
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
        row["tank_kg"] = cp["native"]["states"][eid]["fuel"]
        clean = [r for r in run["laps"] if r["clean"]]
        report = dict(
            session=active["id"],
            variant=stage.get("variant"),
            laps=run["laps"],
            forecast=run["forecast"],
            decision=run["decision"] or ("observed" if clean else "no-clean-lap"),
            hypothesis=run["trial"],
            engineer=row["brief"]["engineer"],
            plan=deepcopy(row["plan"]),
        )
        if clean:
            row["memory"] = dict(
                session=active["id"],
                driver=clean[-1]["driver"],
                seconds=clean[-1]["seconds"],
                setup=dict(row["setup"]),
                decision=report["decision"],
            )
        if (
            stage.get("variant") == "b"
            and row["plan"]["pair"]
            and row["reports"]
            and clean
        ):
            before = next(
                (lap for lap in row["reports"][-1]["laps"] if lap["clean"]), None
            )
            if before:
                for pair in row["brief"]["lab"]:
                    if pair["b"] == row["plan"]["pair"]["b"]:
                        row["correlations"].append(
                            engineers.correlate(pair, before, clean[0])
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
        for code, measures in [
            (
                "programme/" + row["plan"]["priority"],
                {
                    "planned_laps": row["plan"]["laps"],
                    "fuel_kg": row["plan"]["fuel_kg"],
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
    weekend["history"].append(dict(stage=dict(stage), order=order))
    weekend["grids"] = qualifying.grids(weekend["series"], weekend["history"])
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
        consume(weekend, session, batch, active["tick"])
        facts.extend(session.event_facts(batch, ctx))
        elapsed = active["tick"] / 50
        # In qualifying a lap begun before the signal can still count.
        overtime = stage["kind"] == "qualifying" and any(
            r["mode"] != "done"
            and (not r["laps"] or r["laps"][-1]["at"] < stage["seconds"])
            for r in active["runs"].values()
        )
        if (
            all(r["mode"] == "done" for r in active["runs"].values())
            or elapsed >= stage["seconds"]
            and (not overtime or elapsed >= stage["seconds"] + 600)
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
        tick=(weekend["active"] or {}).get("tick"),
        entries={
            eid: row for eid, row in weekend["entries"].items() if row["org"] == own
        },
        parc_ferme=sorted(weekend["locked"]),
    )

"""Race 8.4 acceptance through the same admission, command, recorder and resume paths as a session."""

import json
from copy import deepcopy
from math import dist, isfinite

import pytest

from .catalog import SEASON_LINEUP
from .race.layouts import Road, VERSION, load_layout
from .race.session import Command, INDEX, PitRequest, Session
from .race.vehicles import opening_vehicle
from .statistics.models import Session as Context

MONZA = "monza:gp"


def inbound(entry="f1-1", layout=MONZA, gap=75):
    car = opening_vehicle(entry, temp=84)
    car["start"].update(s=load_layout(layout).track.entry - gap, d=0.0, v=18.0)
    return car


def saved(session):
    return json.loads(json.dumps(session.checkpoint(), allow_nan=False))


def state(session, entry):
    return session.checkpoint()["native"]["states"][entry]


def scheduled(layout, cars, requests, **options):
    sim = Session(layout, cars, **options)
    sim.schedule(
        [
            (1, car["entry"], Command(service=req))
            for car, req in zip(cars, requests, strict=True)
        ]
    )
    return sim


def one(batch, kind):
    (event,) = [e for e in batch["events"] if e["kind"] == kind]
    return event


def test_wing_damage_changes_forces_and_lap_then_repair_preserves_life():
    def lap(damage):
        sim = Session("brands-hatch:gp", [opening_vehicle("f1-1", temp=85)])
        cp = saved(sim)
        cp["native"]["states"]["f1-1"]["parts"]["rear-wing"]["damage"] = damage
        sim = Session.resume(cp)
        events = sim.advance(6500, sample_every=0)["events"]
        return next(e["elapsed_s"] for e in events if e["kind"] == "lap")

    assert lap(0.55) > lap(0)
    car = inbound()
    sim = scheduled(MONZA, [car], [PitRequest(repair=True)])
    cp = saved(sim)
    wing = cp["native"]["states"]["f1-1"]["parts"]["rear-wing"]
    wing.update(wear=0.22, damage=0.55, distance=1250000)
    sim = Session.resume(cp)
    b = sim.advance(3500, sample_every=5)
    repair = next(
        e
        for e in b["events"]
        if e["kind"] == "component-repair" and e["slot"] == "rear-wing"
    )
    assert repair["measurements"]["distance_m"] > wing["distance"]
    fitted = sim.component_states()[car["components"]["rear-wing"]["instance"]]["state"]
    assert fitted["wear"] >= wing["wear"] and fitted["damage"] == 0


def test_contact_severity_and_component_identity():
    def impact(delta):
        a, b = inbound(), inbound("f1-4")
        a["start"].update(s=320, v=20 + delta)
        b["start"].update(s=325.9, v=20)
        sim = Session(MONZA, [a, b])
        sim.schedule([(0, v["entry"], Command(automatic=False)) for v in (a, b)])
        batch = sim.advance(40, sample_every=1)
        assert any(e["kind"] == "contact" for e in batch["events"])
        return sim, batch

    light, b = impact(4)
    assert not any(e["kind"] == "retirement" for e in b["events"])
    assert light.component_states()["f1-4/rear-wing/01"]["state"]["damage"] > 0
    assert any(e["other"] == "f1-1" and e["slot"] == "rear-wing" for e in b["events"])
    hard, b = impact(62)
    assert state(hard, "f1-1")["retired"]
    assert one(b, "retirement")["other"] == "chassis"


def test_exhausted_and_sudden_failures_diagnosis_and_load_management():
    car = inbound()
    car["start"].update(s=350, v=60)
    start = saved(Session(MONZA, [car]))

    def run(wear, budget, throttle):
        cp = deepcopy(start)
        engine = cp["native"]["states"]["f1-1"]["parts"]["engine"]
        engine.update(wear=wear, hazard_left=budget)
        sim = Session.resume(cp)
        sim.schedule(
            [(0, "f1-1", Command(automatic=False, throttle=1, load_limit=throttle))]
        )
        b = sim.advance(450, sample_every=1)
        return b, state(sim, "f1-1")

    b, s = run(0.99999999, 10, 1)
    assert one(b, "component-failure")["cause"] == "life-exhausted" and s["retired"]
    b, s = run(0.87, 1e-8, 1)
    assert one(b, "component-failure")["cause"] == "load-fatigue"
    assert s["v"] == 0 and b["rows"]["f1-1"][-1][INDEX["combustion_kw"]] == 0
    a, full = run(0.84, 10, 1)
    b, gentle = run(0.84, 10, 0.5)
    assert one(a, "component-warning")["slot"] == "engine"
    assert full["parts"]["engine"]["wear"] > gentle["parts"]["engine"]["wear"]
    assert full["fuel"] < gentle["fuel"] and full["distance"] > gentle["distance"]


@pytest.mark.parametrize(
    ("entry", "layout"),
    [
        ("f1-1", MONZA),
        ("dtm-1", "brands-hatch:gp"),
        ("wec-5", "circuit-de-la-sarthe:24h"),
    ],
)
def test_full_physical_stop_separate_loss_continuity_and_resources(entry, layout):
    car = inbound(entry, layout)
    spare = next(iter(car["spares"]))
    car["spares"][spare]["compound"] = "wet"
    wec = car["series"] == "wec"
    req = PitRequest(
        tyres=spare, driver=car["crew"][1]["id"] if wec else "", fuel=9 if wec else 0
    )
    sim = scheduled(layout, [car], [req])
    batch = sim.advance(6500, sample_every=2)
    arrival = one(batch, "pit-entry")
    assert arrival["time_s"] > 1 * 0.02
    limit = arrival["measurements"]["speed_limit_m_s"]
    assert (
        max(r[INDEX["speed_m_s"]] for r in batch["rows"][entry] if r[INDEX["pit_road"]])
        <= limit
    )
    timing = one(batch, "pit-exit")["measurements"]
    assert timing["pit_lane_s"] > timing["pit_loss_s"] > timing["service_s"] > 0
    assert timing["pit_loss_s"] == pytest.approx(
        timing["pit_lane_s"] - timing["reference_s"]
    )
    assert one(batch, "pit-service-end")["measurements"]["fuel_added_kg"] == req.fuel
    rows = batch["rows"][entry]
    for a, b in zip(rows, rows[1:]):
        if not (a[INDEX["pit_road"]] or b[INDEX["pit_road"]]):
            continue
        assert dist(a[3:6], b[3:6]) <= 0.04 * (max(a[9], b[9]) + 3)
    mounted = [r for r in rows if r[INDEX["set_index"]] == 1]
    assert mounted and mounted[0][INDEX["fl_core_c"]] == pytest.approx(22, abs=0.1)
    assert mounted[-1][INDEX["fl_core_c"]] > mounted[0][INDEX["fl_core_c"]]
    sets = sim.tyre_sets()
    assert (
        sets[spare]["compound"] == "wet"
        and sets[car["tyre_set"]]["tyres"][0]["wear"] > 0
    )
    assert len(sets) == 2 and len(sim.component_states()) == len(car["components"]) + 1
    if wec:
        assert one(batch, "driver-change")["driver_index"] == 1
        assert any(0 < b[12] - a[12] < 1 for a, b in zip(rows, rows[1:]))
        assert max(r[12] for r in rows) <= car["start"]["fuel"] + 9


def test_clean_reference_and_cooling_of_a_removed_set():
    car = inbound()
    entry = car["entry"]
    sim = Session(MONZA, [car])
    sim.advance(1500, sample_every=0)
    before = state(sim, entry)["stop"]["clean_transit"]
    assert before > 0
    sim.schedule(
        [(1500, entry, Command(service=PitRequest(tyres=next(iter(car["spares"])))))]
    )
    batch = sim.advance(9500, sample_every=0)
    exit_event = one(batch, "pit-exit")
    assert exit_event["cause"] == "measured-reference"
    assert exit_event["measurements"]["reference_s"] == before
    removed = sim.tyre_sets()[car["tyre_set"]]["tyres"]
    sim.advance(500, sample_every=0)
    cooled = sim.tyre_sets()[car["tyre_set"]]["tyres"]
    for first, later in zip(removed, cooled, strict=True):
        assert later["core"] < first["core"]
        assert later["wear"] == first["wear"]


def test_late_call_cannot_remove_kinetic_energy_at_entry():
    car = inbound(gap=1)
    car["start"]["v"] = 55
    sim = Session(MONZA, [car])
    sim.schedule([(0, car["entry"], Command(service=PitRequest()))])
    batch = sim.advance(100, sample_every=1)
    arrival = one(batch, "pit-entry")["measurements"]
    assert arrival["speed_m_s"] > 2 * arrival["speed_limit_m_s"]
    assert batch["rows"][car["entry"]][-1][9] < arrival["speed_m_s"]


def test_double_stack_occupies_one_bay_and_replays_queued_orders():
    cars = [inbound(), inbound("f1-30", gap=86)]
    cars[0]["mechanics"].update(skill=0.36, cohesion=0.25, precision=0.50, fatigue=0.8)
    requests = [
        PitRequest(tyres=next(iter(cars[0]["spares"])), repair=True),
        PitRequest(repair=True),
    ]
    sim = scheduled(MONZA, cars, requests, seed=12)
    start = saved(sim)
    start["native"]["states"]["f1-1"]["parts"]["rear-wing"]["damage"] = 0.7
    sim = Session.resume(start)
    events = []
    for _ in range(90):
        b = sim.advance(25, sample_every=5)
        events.extend(b["events"])
        s = state(sim, "f1-30")
        if s["stop"]["queue_s"] > 0.14:
            break
    assert s["stop"]["queue_s"] > 0.14
    queued = saved(sim)
    assert queued["native"]["states"]["f1-1"]["stop"]["phase"] == 3
    replay = Session.resume(queued)
    chunks = [sim.advance(n, sample_every=5) for n in (71, 429, 2250)]
    tail = replay.advance(2750, sample_every=5)
    assert [e for b in chunks for e in b["events"]] == tail["events"]
    for k in tail["rows"]:
        assert [r for b in chunks for r in b["rows"][k]] == tail["rows"][k]
    assert saved(sim) == saved(replay)
    events += tail["events"]
    assert [e["entry"] for e in events if e["kind"] == "pit-service-start"] == [
        "f1-1",
        "f1-30",
    ]
    first, second = [e for e in events if e["kind"] == "pit-exit"]
    assert (
        first["measurements"]["queue_s"] == 0 and second["measurements"]["queue_s"] > 0
    )
    assert not any(e["kind"] == "contact" for e in events)
    # Stable IDs also break equal-tick command ties with reversed admission order.
    reversed_cp = deepcopy(start)
    reversed_cp["config"]["field"].reverse()
    other = Session.resume(reversed_cp)
    other.advance(saved(sim)["native"]["tick"], sample_every=0)
    assert saved(other)["native"] == saved(sim)["native"]


def test_unsafe_release_holds_for_fast_lane_and_then_rechecks():
    cars = [inbound("f1-4"), inbound("f1-1", gap=110)]
    sim = scheduled(MONZA, cars, [PitRequest(), PitRequest()])
    cp = saved(sim)
    field = {v["entry"]: v["service"] for v in cp["config"]["field"]}
    # A release at the upstream box with the next team approaching its own box.
    first, passing = sorted(field, key=lambda k: field[k]["bay"])
    bay = field[first]["bay"]
    states = cp["native"]["states"]
    cp["native"].update(tick=2000, queue=[])
    for k, s in states.items():
        s.update(
            road=1,
            s=bay if k == first else bay - 14,
            d=field[k]["offset"] if k == first else 0.0,
            v=0 if k == first else 14,
        )
        s["stop"].update(
            phase=4 if k == first else 2,
            entered=600,
            ready=500,
            jobs=dict(box=True, repair=False, driver="", tyres="", fuel=0),
        )
    sim = Session.resume(cp)
    b = sim.advance(1, sample_every=1)
    assert (
        one(b, "unsafe-release-held")["cause"] == passing
        and b["rows"][first][0][9] == 0
    )
    resumed = Session.resume(saved(sim))
    tail = sim.advance(400, sample_every=2)
    assert tail == resumed.advance(400, sample_every=2)
    assert any(
        e["kind"] == "pit-release" and e["entry"] == first for e in tail["events"]
    )
    assert not any(e["kind"] == "contact" for e in tail["events"])


def test_full_spa_field_clears_the_downhill_pit_exit():
    from scripts.benchmark_dynamics import run

    result = run("f1", 360, 10, None, pit_cycle=True)
    assert result["queued_entries"] > 0
    assert result["completed_stops"] >= result["cars"] - result["retired"] > 0


def test_exit_yields_before_ribbons_overlap_with_faster_traffic():
    layout = "circuit-de-la-sarthe:24h"
    pit_car, main_car = [
        inbound(e, layout, gap=75 + i * 15) for i, e in enumerate(("wec-6", "wec-51"))
    ]
    cp = saved(Session(layout, [pit_car, main_car]))
    track = load_layout(layout).track
    pit, main = (track.ribbon(r) for r in (Road.pit, Road.circuit))
    # Locate the outer edge independently using the surveyed ribbons. Le Mans
    # already shares pavement well upstream of the topological junction.
    for offset in range(0, 400, 2):
        x, y, z, *_ = pit.sample([[pit.length - offset, 0]])[0]
        station, lateral, separation = main.project([[x, y, z]])[0]
        frame = main.sample([[station, 0]])[0]
        if separation > frame[7 if lateral > 0 else 8] + pit_car["spec"]["width"] / 2:
            break
    assert offset > 50
    native = cp["native"]
    native["tick"] = 2000
    emerging = native["states"]["wec-6"]
    emerging.update(road=1, s=pit.length - offset - 30, v=12, d=0)
    emerging["stop"].update(
        phase=5,
        entered=400,
        started=600,
        end=850,
        jobs=dict(box=True, tyres="", repair=False, fuel=0, driver=""),
    )
    native["states"]["wec-51"].update(s=(station - 160) % main.length, v=50, d=0)
    sim = Session.resume(cp)
    batch = sim.advance(3500, sample_every=5)
    assert one(batch, "pit-merge-held")["cause"] == "wec-51"
    assert one(batch, "pit-exit")["entry"] == "wec-6"
    assert all(e["kind"] not in {"contact", "retirement"} for e in batch["events"])


def test_service_permissions_and_shared_serial_reservation_are_atomic():
    sim = Session(MONZA, [inbound()])
    for req in (
        PitRequest(fuel=1),
        PitRequest(driver="unknown"),
        PitRequest(tyres="absent"),
        PitRequest(fuel=float("nan")),
    ):
        before = saved(sim)
        with pytest.raises(ValueError):
            sim.schedule([(3, "f1-1", Command()), (4, "f1-1", Command(service=req))])
        assert saved(sim) == before
    kart = next(
        e["id"] for e in SEASON_LINEUP["entries"].values() if e["category"] == "OK"
    )
    with pytest.raises(ValueError, match="regulations"):
        scheduled(
            "rdby-karting-ring:international",
            [opening_vehicle(kart)],
            [PitRequest()],
            kind="race",
        )
    cars = [inbound(), inbound("f1-30", gap=88)]
    req = PitRequest(tyres=next(iter(cars[0]["spares"])))
    sim = scheduled(MONZA, cars, [req, req])
    b = sim.advance(3, sample_every=0)
    assert one(b, "pit-request-rejected")["cause"] == "tyre-set-unavailable"
    assert state(sim, "f1-30")["stop"]["phase"] == 0
    broken = saved(sim)
    states = broken["native"]["states"]
    states["f1-30"]["stop"] = deepcopy(states["f1-1"]["stop"])
    with pytest.raises(ValueError, match="tyre ownership"):
        Session.resume(broken)


def test_archive_attributes_service_stints_compounds_and_odometer():
    car = inbound("wec-5", "circuit-de-la-sarthe:24h")
    car["day"] = "2025-06-15"
    entry = car["entry"]
    spare = next(iter(car["spares"]))
    sim = scheduled(
        "circuit-de-la-sarthe:24h",
        [car],
        [PitRequest(driver=car["crew"][1]["id"], tyres=spare, fuel=22)],
    )
    ctx = Context(
        org=car["org"],
        org_name=car["entrant"],
        series=car["series"],
        season="wec-2025",
        regulation=car["configuration"]["regulation"],
        round="le-mans",
        session="race-sunday",
        session_kind="test",
        track="circuit-de-la-sarthe",
        layout="circuit-de-la-sarthe:24h",
        layout_version=VERSION,
        entry=entry,
        car=car["car"],
    )
    # Save and resume while fuel is physically flowing, before the tyre service.
    for _ in range(120):
        sim.advance(50, sample_every=0)
        s = state(sim, entry)
        if 0 < s["stop"]["fuel_added"] < 22:
            break
    assert 0 < s["stop"]["fuel_added"] < 22
    clone = Session.resume(saved(sim))
    b = sim.advance(3100, sample_every=10)
    assert b == clone.advance(3100, sample_every=10)
    blocks = list(sim.channel_blocks(b, {entry: ctx}, period_ticks=10))
    wheel_blocks = [v for v in blocks if v.channel == "wear"]
    assert {v.context.component.instance for v in wheel_blocks} == {
        f"{serial}/{corner}"
        for serial in [car["tyre_set"], spare]
        for corner in ["fl", "fr", "rl", "rr"]
    }
    assert {v.context.person for v in wheel_blocks} == {
        p["id"] for p in car["crew"][:2]
    }
    facts = list(sim.event_facts(b, {entry: ctx})) + list(
        sim.component_facts({entry: ctx})
    )
    assert any(v.data.kind == "pit-stop" and v.data.code == "pit-exit" for v in facts)
    measured = [v for v in facts if getattr(v.data, "code", None) == "odometer"]
    assert {
        v.data.context.component.instance for v in measured
    } == sim.component_states().keys()
    assert all(v.access == "technical" for v in measured)
    assert all(
        isfinite(m.value) for v in facts for m in getattr(v.data, "measurements", [])
    )
    assert len({v.data.source_id for v in facts}) == len(facts)


def test_career_commit_is_atomic_idempotent_and_restores_used_stock(
    tmp_path, monkeypatch
):
    from . import components, storage
    from .race.vehicles import career_vehicle
    from .statistics import facts
    from .statistics.models import Batch
    from .test_career import create

    monkeypatch.setenv("AUTOSPORT_DATA_DIR", str(tmp_path))
    cid = create()["id"]
    with storage.transaction(write=True) as db:
        career = storage.checkpoint(db, cid)
        entry = "f1-4"
        car = career_vehicle(career, entry)
        car["start"].update(s=load_layout(MONZA).track.entry - 60, d=0.0, v=18.0)
        spare = next(iter(car["spares"]))
        car["spares"][spare]["compound"] = "wet"
        sim = scheduled(MONZA, [car], [PitRequest(tyres=spare)])
        sim.advance(3500, sample_every=0)
        stale = deepcopy(career)
        stale["components"]["condition"][spare] = dict(
            distance_m=300, wear_ppm=700, damaged=False
        )
        before = deepcopy(stale["components"])
        with pytest.raises(ValueError, match="stock movement"):
            sim.apply_service(stale, "p1-monza")
        assert stale["components"] == before
        sim.apply_service(career, "p1-monza")
        committed = deepcopy(career["components"])
        sim.apply_service(career, "p1-monza")
        assert career["components"] == committed
        ctx = Context(
            org=car["org"],
            org_name="McLaren",
            series="f1",
            season="f1-2025",
            regulation=car["configuration"]["regulation"],
            round="monza",
            session="p1-monza",
            session_kind="test",
            track="monza",
            layout=MONZA,
            layout_version=VERSION,
            entry=entry,
            car=car["car"],
        )
        odometers = Batch(facts=list(sim.component_facts({entry: ctx})))
        for _ in range(2):
            facts.record(db, cid, odometers)
        assert db.execute(
            "SELECT COUNT(*) FROM stat_fact WHERE career=? AND kind='technical-event'",
            (cid,),
        ).fetchone()[0] == len(odometers.facts)
        storage.store(db, cid, career)
    with storage.transaction() as db:
        career = storage.checkpoint(db, cid)
        assert components.mounting(career, entry)["tyre"] == spare
        next_car = career_vehicle(career, entry)
        assert next_car["compound"] == "wet"
        follow = Session(MONZA, [next_car])
        assert follow.tyre_sets()[spare] == sim.tyre_sets()[spare]
        for serial, part in follow.component_states().items():
            assert part == sim.component_states()[serial]
        follow.advance(100, sample_every=0)
        with pytest.raises(ValueError, match="Conflicting service receipt"):
            follow.apply_service(career, "p1-monza")


def test_crew_skills_rest_and_rework_have_reproducible_time_costs():
    car = inbound()

    def work(seed, skills):
        vehicle = deepcopy(car)
        vehicle["mechanics"].update(skills)
        sim = scheduled(
            MONZA, [vehicle], [PitRequest(tyres=next(iter(car["spares"])))], seed=seed
        )
        b = sim.advance(2700, sample_every=0)
        end = one(b, "pit-service-end")
        return end["measurements"]["service_s"], [
            e for e in b["events"] if e["kind"] == "pit-rework"
        ]

    fresh = dict(skill=1.0, precision=1.0, cohesion=1.0, fatigue=0.0)
    tired = dict(skill=0.25, precision=0.08, cohesion=0.20, fatigue=0.85)
    baseline, errors = work(0, fresh)
    assert not errors
    samples = [work(seed, tired) for seed in range(10)]
    assert all(t > baseline for t, _ in samples)
    failed = next(i for i, (_, events) in enumerate(samples) if events)
    nominal = next(t for t, events in samples if not events)
    t, errors = samples[failed]
    assert t - nominal == pytest.approx(errors[0]["measurements"]["delay_s"], abs=0.02)
    assert work(failed, tired) == samples[failed]


def test_npc_boxes_for_a_puncture_and_rejects_corrupt_checkpoints():
    car = inbound()
    car["start"]["tyres"][1]["punctured"] = True
    sim = Session(MONZA, [car])
    b = sim.advance(3500, sample_every=5)
    assert one(b, "component-failure")["cause"] == "puncture"
    assert one(b, "pit-exit") and not state(sim, "f1-1")["tyres"][1]["punctured"]
    cp = saved(sim)
    for field, value in (("mounted", 333), ("phase", 56), ("queue_s", -1)):
        broken = deepcopy(cp)
        broken["native"]["states"]["f1-1"]["stop"][field] = value
        with pytest.raises(ValueError):
            Session.resume(broken)
    broken = deepcopy(cp)
    broken["native"]["states"]["f1-1"]["parts"]["engine"]["temperature"] = float("nan")
    with pytest.raises(ValueError):
        Session.resume(broken)

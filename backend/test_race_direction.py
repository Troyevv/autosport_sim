"""Spatial physics, marshal evidence and service on the public session boundary."""

from collections import Counter
from copy import deepcopy
import json

import pytest
from _race_space import Road

from .race.layouts import VERSION, load_layout
from .race.session import Command, INDEX, PitRequest, Session
from .statistics.models import Session as Context
from .test_race_dynamics import CAR, MONZA, vehicle


def saved(session):
    return json.loads(json.dumps(session.checkpoint(), allow_nan=False))


def front(centre=0.04, radius=0.3, rate=95, start=0, end=80):
    return dict(
        start_s=start,
        end_s=end,
        centre=centre,
        radius=radius,
        drift_m_s=2,
        rain_mm_h=rate,
    )


def test_local_showers_runoff_passages_drying_and_forecast_isolation():
    v = vehicle(s=350, d=0, v=35)
    parked = vehicle(s=350, d=0, v=0)
    length = load_layout(MONZA).track.ribbon(Road.circuit).length
    weather = dict(fronts=[front(centre=350 / length, radius=0.09, rate=90, end=40)])
    session = Session(MONZA, [v], weather=weather)
    empty_lane = Session(MONZA, [parked], weather=weather)
    empty_lane.schedule([(0, CAR, Command(automatic=False, brake=1))])
    session.advance(2000, sample_every=0)
    empty_lane.advance(2000, sample_every=0)
    wet = session.surface(450, 0)
    dry = session.surface(length * 0.6, 0)
    assert wet["water_mm"] > 0.7 and dry["water_mm"] == 0
    assert wet["asphalt_c"] < dry["asphalt_c"]
    assert session.surface(398, 0)["rubber"] > empty_lane.surface(398, 0)["rubber"]
    assert len({session.surface(450, d)["water_mm"] for d in (-4, 0, 4)}) > 1
    session.advance(8000, sample_every=0)
    assert session.surface(450, 0)["water_mm"] < wet["water_mm"]

    # Two indistinguishable histories must issue the same forecast even if the
    # actual future forcing at this post is completely different.
    storm = Session(
        MONZA, [parked], weather=dict(fronts=[front(centre=0.1, start=60, end=100)])
    )
    clear = Session(MONZA, [parked], weather={})
    for s in (storm, clear):
        s.advance(200, sample_every=0)
    assert storm.forecast(0.1 * length, 90) == clear.forecast(0.1 * length, 90)
    for s in (storm, clear):
        s.advance(4000, sample_every=0)
    assert (
        storm.surface(0.1 * length, 0)["rain_mm_h"]
        > clear.surface(0.1 * length, 0)["rain_mm_h"]
    )


def test_observed_corridor_and_measured_per_wheel_grip():
    v = vehicle(s=350, d=0, v=34)
    initial = saved(Session(MONZA, [v], kind="practice", water_mm=1))
    responses = []
    for side in (-1, 1):
        cp = deepcopy(initial)
        # Controlled A/B with mirrored film and rubber. Same tyres, seed, bend
        # and driver; neither configuration specifies a racing line.
        for strip in cp["native"]["world"]["strips"]:
            for j, cell in enumerate(strip):
                cell[:2] = [0.05, 0.1] if (j - 4) * side > 0 else [3, 0.9]
        s = Session.resume(cp)
        data = s.advance(32, sample_every=1)["rows"][CAR]
        responses.append(
            (
                s.checkpoint()["native"]["states"][CAR]["driver_state"]["lane"],
                data[-1][INDEX["d_m"]],
            )
        )
        assert data[0][INDEX["fl_mu"]] != data[0][INDEX["fr_mu"]]
    assert responses[0][0] < -1 and responses[1][0] > 1
    assert responses[0][1] < 0 < responses[1][1]


def test_vsc_delta_case_no_action_and_drive_through_execution():
    cars = [
        vehicle(s=350, v=60),
        vehicle("f1-4", s=356, v=45),
        vehicle("f1-44", s=4800, v=55),
    ]
    s = Session(MONZA, cars, kind="race", weather={})
    s.schedule(
        [(0, v["entry"], Command(automatic=False, throttle=0.6)) for v in cars]
        + [(200, v["entry"], Command()) for v in cars]
    )
    events = s.advance(150, sample_every=0)["events"]
    cp = saved(s)
    assert cp["native"]["world"]["mode"] == 1
    assert cp["native"]["states"]["f1-44"]["sport"]["delta"] < 0
    replay = Session.resume(cp)
    for n in (450, 2000, 6000, 6000, 4000):
        batch = s.advance(n, sample_every=5)
        assert replay.advance(n, sample_every=5) == batch
        events.extend(batch["events"])
        if any(e["kind"] == "penalty-served" and e["entry"] == "f1-44" for e in events):
            break
    assert any(e["cause"] == "no-further-action" for e in events)
    subject = [e for e in events if e["entry"] == "f1-44"]
    case = next(
        e for e in subject if e["cause"] == "vsc-delta" and e["kind"] == "investigation"
    )
    assert case["measurements"]["delta_s"] < 0
    assert any(
        e["cause"] == "drive-through"
        and e["sequence"] == case["sequence"]
        and e["kind"] == "penalty-served"
        for e in subject
    )
    assert not any(e["kind"] == "pit-service-start" for e in subject)


def test_red_flag_restart_from_standing_water_checkpoints():
    s = Session(MONZA, [vehicle(v=8)], kind="race", weather={}, water_mm=8.12)
    replay = Session.resume(saved(s))
    phases = []
    for _ in range(3600):
        batch = s.advance(50, sample_every=5)
        assert replay.advance(50, sample_every=5) == batch
        for e in batch["events"]:
            if e["kind"] == "flag":
                phases.append(e["cause"])
                replay = Session.resume(saved(s))
        if phases[-1:] == ["green"]:
            break
    assert phases == ["red", "restart", "green"]
    assert s.advance(150, sample_every=1)["rows"][CAR][-1][INDEX["speed_m_s"]] > 1


def test_storm_collision_recovery_mass_stops_sanctions_finish_and_replay(
    tmp_path, monkeypatch
):
    from . import storage
    from .test_career import create
    from .statistics import facts as archive
    from .statistics.models import Batch

    track = load_layout(MONZA).track
    field = [
        vehicle(s=45, v=82),
        vehicle("f1-4", s=51, v=20),
        vehicle("f1-44", s=track.entry - 3, v=37),
        vehicle("f1-16", s=track.entry - 25, v=24),
    ]
    contexts = {}
    reserved = set()
    jobs = []
    for car in field:
        entry = car["entry"]
        car["day"] = "2025-03-16"
        contexts[entry] = Context(
            org=car["org"],
            org_name=car["org"],
            series="f1",
            season="2025",
            regulation=car["configuration"]["regulation"],
            round="monza",
            session="wet-heat",
            session_kind="race",
            track="monza",
            layout=MONZA,
            layout_version=VERSION,
            entry=entry,
            car=car["car"],
        )
    for car in field[2:]:
        spare = next((k for k in sorted(car["spares"]) if k not in reserved), "")
        if spare:
            for mate in field[2:]:
                if spare in mate["spares"]:
                    mate["spares"][spare]["compound"] = "wet"
            reserved.add(spare)
        jobs.append((0, car["entry"], Command(service=PitRequest(tyres=spare))))

    def start(field):
        s = Session(
            MONZA,
            field,
            kind="race",
            seed=13,
            distance_laps=3,
            weather={"fronts": [front()]},
        )
        s.schedule(
            jobs
            + [(0, v["entry"], Command(automatic=False)) for v in originals[:2]]
            + [(12, v["entry"], Command()) for v in originals[:2]]
        )
        return s

    originals = field
    live = start(field)
    npc = start(list(reversed(field)))
    replay = Session.resume(saved(live))
    seen = set()
    events = []
    for i in range(1400):
        # Split the live clock differently. NPC records no sample channels.
        a = live.advance(15, sample_every=25)
        b = live.advance(35, sample_every=25)
        result = replay.advance(50, sample_every=25)
        assert (
            result["events"]
            == a["events"] + b["events"]
            == npc.advance(50, sample_every=0)["events"]
        )
        for key in result["rows"]:
            assert result["rows"][key] == a["rows"].get(key, []) + b["rows"].get(
                key, []
            )
        events.extend(result["events"])
        stages = {(e["kind"], e["cause"]) for e in result["events"]}
        if stages - seen:
            assert (
                live.checkpoint()["native"]
                == npc.checkpoint()["native"]
                == replay.checkpoint()["native"]
            )
            replay = Session.resume(saved(live))
            seen.update(stages)
        if all(r["status"] != "running" for r in live.classification()):
            break
    assert all(r["status"] != "running" for r in live.classification())
    counts = Counter(e["kind"] for e in events)
    for kind in (
        "contact",
        "weather",
        "sc-gathered",
        "vehicle-recovered",
        "debris-cleared",
        "tyre-change",
        "pit-queue",
        "penalty-hold",
        "penalty-served",
        "chequered",
    ):
        assert counts[kind], kind
    assert {"sc-deploy", "sc-train", "sc-in", "green"} <= {
        e["cause"] for e in events if e["kind"] == "flag"
    }
    assert len({e["entry"] for e in events if e["kind"] == "pit-exit"}) >= 2
    holds = [e for e in events if e["kind"] == "penalty-hold"]
    for hold in holds:
        release = next(
            e
            for e in events
            if e["kind"] == "penalty-served"
            and e["entry"] == hold["entry"]
            and e["time_s"] > hold["time_s"]
        )
        assert release["time_s"] - hold["time_s"] >= hold["measurements"]["hold_s"]
    facts = list(live.event_facts({"events": events}, contexts))
    assert facts == list(npc.event_facts({"events": events}, contexts))
    penalties = [f.data for f in facts if f.data.kind == "penalty"]
    sources = {f.source_id for f in penalties}
    assert len(sources) == len(penalties)
    assert all(f.related_event in sources for f in penalties if f.related_event)
    assert not any(
        m.quantity.endswith("_brake") for f in penalties for m in f.measurements
    )
    results = list(live.result_facts(contexts))
    assert (
        results
        == list(npc.result_facts(contexts))
        == list(replay.result_facts(contexts))
    )
    monkeypatch.setenv("AUTOSPORT_DATA_DIR", str(tmp_path))
    cid = create()["id"]
    with storage.transaction(True) as db:
        for _ in range(2):
            archive.record(db, cid, Batch(facts=facts + results))
        assert db.execute(
            "SELECT COUNT(*) FROM stat_fact WHERE career=? AND session=?",
            (cid, "wet-heat"),
        ).fetchone()[0] == sum(
            getattr(f.data.context, "session", None) == "wet-heat"
            for f in facts + results
        )
    assert all(
        f.data.context.person is None and f.data.context.org is None
        for f in facts
        if f.data.kind in {"race-control", "weather"}
    )
    assert len(results) == len(field)
    assert any(
        f.data.status == "not-classified" and f.data.place is None for f in results
    )


def test_braking_budget_responds_to_compound_and_water():
    def stop(water, compound, temp):
        car = vehicle(s=350, d=0, v=55, compound=compound, temp=temp)
        s = Session(MONZA, [car], water_mm=water, weather={})
        s.schedule([(0, CAR, Command(automatic=False, brake=0.85))])
        rows = s.advance(1700, sample_every=1)["rows"][CAR]
        return next(r[INDEX["distance_m"]] for r in rows if r[INDEX["speed_m_s"]] < 10)

    assert stop(0, "C3", 95) < stop(1.7, "wet", 65) < stop(1.7, "C3", 95)


def test_timing_adjustments_use_finish_clock_laps_and_identity():
    cars = [vehicle(s=400), vehicle("f1-4", s=420), vehicle("f1-44", s=440)]
    sim = Session(MONZA, cars, kind="race", weather={}, distance_laps=4)
    cp = saved(sim)
    native = cp["native"]
    native["tick"] = 15000
    native["world"]["chequered"] = 250.0
    for car, laps, time in zip(cars, [4, 4, 3], [250.0, 253.0, 252.0], strict=True):
        st = native["states"][car["entry"]]
        st.update(completed_laps=laps, last_gate=time, last_gate_index=laps, lap=laps)
        st["sport"].update(finish=time, finish_laps=laps)
    # A decision notified at the finish cannot be served on the cooldown lap.
    case = dict(
        id=1,
        entry=CAR,
        other="",
        reason="pit-speed",
        evidence={"excess_m_s": 2.5},
        opened=12400,
        decided=12450,
        due_lap=7,
        remedy=3,
        status=1,
        reconsidered=False,
        review_pending=False,
    )
    native["world"]["cases"] = [case]
    rows = Session.resume(cp).classification()
    assert [r["entry"] for r in rows] == ["f1-4", CAR, "f1-44"]
    assert rows[1]["elapsed_s"] == 250 and rows[1]["adjusted_s"] == 255
    assert [r["class_place"] for r in rows] == [1, 2, 3]
    for code, conversion in [(4, 20), (5, 30)]:
        case["remedy"] = code
        assert Session.resume(cp).classification()[1]["penalty_s"] == conversion
    case.update(reason="vsc-delta", remedy=4, due_lap=4)
    native["states"][CAR]["sport"].update(finish=-1.0, finish_laps=0)
    native["states"][CAR]["command"]["automatic"] = False
    s = Session.resume(cp)
    events = s.advance(3, sample_every=0)["events"]
    assert any(e["cause"] == "black" and e["entry"] == CAR for e in events)
    assert (
        s.classification()[-1]["status"] == "disqualified"
        and s.classification()[-1]["place"] == 0
    )


def test_local_yellow_pass_return_and_regulated_review():
    subject = vehicle(s=300, d=-2, v=46)
    leader = vehicle("f1-4", s=316, d=2, v=30)
    cp = saved(Session(MONZA, [subject, leader], kind="race", weather={}))
    # Replay an existing marshal report of debris on the verge.
    cp["native"]["world"]["hazards"] = [
        dict(
            entry="f1-4",
            station=415.0,
            offset=7.0,
            cleared_at=500,
            recovery=False,
            obstructs=False,
        )
    ]
    s = Session.resume(cp)
    s.schedule(
        [
            (0, CAR, Command(automatic=False, throttle=0.2)),
            (0, "f1-4", Command(automatic=False, throttle=0.45)),
        ]
    )
    es = s.advance(140, sample_every=0)["events"]
    assert any(e["cause"] == "yellow" for e in es)
    case = next(
        e["sequence"]
        for e in es
        if e["kind"] == "investigation" and e["cause"] == "restricted-pass"
    )
    assert any(e["cause"] == "return-position" and e["sequence"] == case for e in es)
    with pytest.raises(ValueError):
        s.request_review(case, "f1-4")
    s.request_review(case, CAR)
    replay = Session.resume(saved(s))
    for sim in (s, replay):
        sim.schedule(
            [
                (140, CAR, Command(automatic=False, brake=0.92)),
                (140, "f1-4", Command(automatic=False, throttle=0.9)),
            ]
        )
    result = s.advance(300, sample_every=5)
    assert result == replay.advance(300, sample_every=5)
    assert any(e["kind"] == "steward-review" for e in result["events"])
    assert any(
        e["kind"] == "penalty-served" and e["sequence"] == case
        for e in result["events"]
    )
    cp["config"]["sporting_rules"]["review"] = False
    restricted = Session.resume(cp)
    with pytest.raises(ValueError, match="regulations"):
        restricted.request_review(case, CAR)


def test_blue_flag_and_corrupt_world_state():
    a, b = vehicle(s=350, v=24), vehicle("f1-4", s=340, v=48)
    cp = saved(Session(MONZA, [a, b], kind="race", weather={}))
    cp["native"]["states"]["f1-4"]["lap"] = 1
    s = Session.resume(cp)
    assert any(
        e["entry"] == CAR and e["cause"] == "blue" for e in s.advance(1)["events"]
    )
    for corrupt in ("surface", "case", "sc"):
        broken = deepcopy(cp)
        if corrupt == "surface":
            broken["native"]["world"]["strips"][0][0][0] = float("nan")
        elif corrupt == "case":
            broken["native"]["states"][CAR]["sport"]["serving"] = 99
        else:
            broken["native"]["world"]["sc_road"] = 4
        with pytest.raises(ValueError):
            Session.resume(broken)


def test_autonomous_tyre_transition_uses_serial_and_can_remount_the_drying_set():
    track = load_layout(MONZA).track
    car = vehicle(s=track.entry - 75, v=25)
    wet = next(iter(car["spares"]))
    car["spares"][wet]["compound"] = "wet"
    s = Session(MONZA, [car], kind="race", water_mm=0.6, weather={})
    first = s.advance(6000, sample_every=0)
    assert any(e["kind"] == "tyre-change" for e in first["events"])
    assert s.tyre_sets()[wet]["compound"] == "wet"
    state = saved(s)
    assert state["native"]["states"][CAR]["stop"]["mounted"] == 1
    replay = Session.resume(state)
    second = s.advance(24000, sample_every=50)
    assert second == replay.advance(24000, sample_every=50)
    assert any(e["kind"] == "tyre-change" for e in second["events"])
    assert s.checkpoint()["native"]["states"][CAR]["stop"]["mounted"] == 0


def test_wec_fcy_bulletin_differs_from_formula_and_requires_finish():
    s = Session(
        MONZA, [vehicle("wec-6", s=350, v=48)], kind="race", duration_s=360, weather={}
    )
    cp = saved(s)
    rules = cp["config"]["sporting_rules"]
    assert (
        rules["full_course_yellow"]
        and rules["must_finish"]
        and rules["classified_fraction"] == 0.7
    )
    cp["native"]["world"]["hazards"] = [
        dict(
            entry="wec-6",
            station=420.0,
            offset=0.0,
            cleared_at=370,
            recovery=False,
            obstructs=True,
        )
    ]
    replay = Session.resume(cp)
    events = replay.advance(100, sample_every=0)["events"]
    assert any(
        e["kind"] == "flag" and e["cause"] == "full-course-yellow" for e in events
    )
    assert replay.race_control()["flags"]["wec-6"] == 4


def test_excursion_evidence_distinguishes_a_shortcut_from_running_wide():
    # The same entry drives through two surveyed corners of Monza without rivals.
    # Both runs cross the white line. Only the inside path saves physical distance.
    for station, offset, speed, steering, return_at, shortcut in [
        (2799, -2.8, 42, -0.4485, 44, True),
        (882, -2, 29, -0.5, 75, False),
    ]:
        s = Session(
            MONZA, [vehicle(s=station, d=offset, v=speed)], kind="race", weather={}
        )
        s.schedule(
            [
                (0, CAR, Command(automatic=False, throttle=0.2, steer=steering)),
                (return_at, CAR, Command()),
            ]
        )
        s.advance(64, sample_every=0)
        cp = saved(s)
        sport = cp["native"]["states"][CAR]["sport"]
        assert sport["outside"] and sport["excursion_driven_m"] > 0
        restored = Session.resume(cp)
        batch = s.advance(400, sample_every=5)
        assert batch == restored.advance(400, sample_every=5)
        case = next(
            e
            for e in batch["events"]
            if e["kind"] == "investigation" and e["cause"] == "track-limits"
        )
        evidence = case["measurements"]
        assert evidence["gained_places"] == 0 and evidence["driven_m"] > 20
        assert (
            evidence["shortened_by_m"] > 1
            if shortcut
            else evidence["shortened_by_m"] == 0
        )

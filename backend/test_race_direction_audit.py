"""Field, timing, evidence and neutralisation regressions for stage 8.5."""

from copy import deepcopy

import pytest
from _race_space import Road

from .catalog import SEASON_LINEUP, lineup_for
from .race.session import Command, Session
from .race.vehicles import opening_vehicle
from .test_race_direction import CAR, MONZA, load_layout, saved, vehicle


def case_for(entry, reason, remedy, *, peer="", evidence=None, due=9):
    return dict(
        id=1,
        entry=entry,
        other=peer,
        reason=reason,
        evidence=evidence or {},
        opened=10,
        decided=60,
        due_lap=due,
        remedy=remedy,
        status=1,
        reconsidered=False,
        review_pending=False,
        yield_paused=0,
    )


@pytest.mark.parametrize("reference_speed,expected", [(50, "time"), (42, "warning")])
def test_no_pass_shortcut_needs_comparable_measured_time(reference_speed, expected):
    # Obtain reference times by driving a legal passage on the same tyre. Replay
    # the next approach on lap two with the same driver and a deliberately cut line.
    reference = Session(
        MONZA, [vehicle(s=2799, d=-2.8, v=reference_speed)], kind="race", weather={}
    )
    reference.advance(250, sample_every=0)
    clean = saved(reference)["native"]["states"][CAR]["sport"]["clean_times"]
    assert len(clean) >= 9
    cp = saved(Session(MONZA, [vehicle(s=2799, d=-2.8, v=42)], kind="race", weather={}))
    cp["native"]["tick"] = 2000
    st = cp["native"]["states"][CAR]
    st.update(lap=1, last_gate=2.0, last_gate_index=1)
    st["sport"]["clean_times"] = clean
    s = Session.resume(cp)
    s.schedule(
        [
            (2000, CAR, Command(automatic=False, throttle=0.2, steer=-0.4485)),
            (2044, CAR, Command()),
        ]
    )
    s.advance(64, sample_every=0)
    replay = Session.resume(saved(s))
    batch = s.advance(196, sample_every=0)
    assert replay.advance(196, sample_every=0) == batch
    inquiry = next(e for e in batch["events"] if e["cause"] == "track-limits")
    m = inquiry["measurements"]
    assert m["gained_places"] == 0 and m["shortened_by_m"] > 1
    if expected == "time":
        assert m["clean_reference_s"] - m["excursion_s"] == pytest.approx(
            m["time_gained_s"]
        )
        assert m["time_gained_s"] > m["timing_uncertainty_s"]
    else:
        assert "time_gained_s" not in m
    assert any(
        e["cause"] == expected and e["sequence"] == inquiry["sequence"]
        for e in batch["events"]
        if e["kind"] == "steward-decision"
    )


def test_calendar_weather_and_overlapping_session_windows(tmp_path, monkeypatch):
    from . import storage
    from .test_career import create

    monkeypatch.setenv("AUTOSPORT_DATA_DIR", str(tmp_path))
    cid = create()["id"]
    with storage.transaction() as db:
        state = storage.checkpoint(db, cid)
    a, b = [
        e
        for e in lineup_for(state)["events"]
        if e["series"] == "f1" and e["kind"] == "round"
    ][:2]

    def admit(event, **kw):
        return Session.for_event(
            dict(state, date=event["start"]),
            event["id"],
            [CAR],
            kind=kw.pop("kind", "practice"),
            **kw,
        )

    first = saved(admit(a))["config"]
    second = saved(admit(b))["config"]
    assert first["seed"] == second["seed"]
    assert first["weather"] == saved(admit(a))["config"]["weather"] != second["weather"]
    assert (
        saved(admit(a, session_id="fp2"))["config"]["weekend_start_s"]
        != first["weekend_start_s"]
    )
    plan = saved(admit(a, weekend_start_s=0))["config"]["weather"]
    f = plan["fronts"][0]
    start = int(f["start_s"] + 10)
    early = admit(a, weekend_start_s=start, session_id="fp1")
    late = admit(a, kind="qualifying", weekend_start_s=start + 12, session_id="q1")
    early.advance(650, sample_every=0)
    late.advance(50, sample_every=0)
    length = (
        load_layout(early.checkpoint()["config"]["layout_id"])
        .track.ribbon(Road.circuit)
        .length
    )
    measured_rain = []
    for fraction in [0.1, 0.25, 0.5, 0.75, 0.90, f["centre"]]:
        rain = early.surface(fraction * length, 0)["rain_mm_h"]
        measured_rain.append(rain)
        assert rain == pytest.approx(late.surface(fraction * length, 0)["rain_mm_h"])
    assert max(measured_rain) > 0
    # Carry an actually driven surface through the unoccupied interval. A
    # parked continuous session is an independent witness for the gap.
    used = admit(a, weekend_start_s=start, session_id="fp1")
    used.advance(95, sample_every=0)
    parked = Session.resume(saved(used))
    parked.schedule([(95, CAR, Command(automatic=False, brake=1))])
    # Choose an unvisited observation post for the physical comparison.
    parked.advance(505, sample_every=0)
    inherited = admit(
        a, weekend_start_s=start + 12, session_id="q1", previous_session=used
    )
    assert inherited.surface(0.5 * length, 0) == parked.surface(0.5 * length, 0)
    assert (
        inherited.forecast(0.5 * length, 30)["rain_low_mm_h"]
        == parked.forecast(0.5 * length, 30)["rain_low_mm_h"]
    )
    with pytest.raises(ValueError, match="same event"):
        admit(b, weekend_start_s=start + 12, previous_session=used)
    replay = Session.resume(saved(late))
    assert replay.advance(32, sample_every=3) == late.advance(32, sample_every=3)


@pytest.mark.parametrize(
    "scenario,reason,remedy",
    [
        ("room", "racing-contact", "no-further-action"),
        ("crowd", "crowding-contact", "time"),
        ("brake", "late-braking-contact", "time"),
    ],
)
def test_measured_contact_responsibility(scenario, reason, remedy):
    if scenario == "brake":
        cars = [vehicle(s=300, v=43), vehicle("f1-4", s=313, v=35)]
        commands = [
            (0, c["entry"], Command(automatic=False, throttle=0.15)) for c in cars
        ]
        commands.append((44, CAR, Command(automatic=False, brake=0.85)))
    elif scenario == "crowd":
        cars = [vehicle(s=195, d=0.62, v=32), vehicle("f1-4", s=195.45, d=4.22, v=32)]
        commands = [
            (0, CAR, Command(automatic=False, throttle=0.2)),
            (0, "f1-4", Command(automatic=False, throttle=0.2, steer=0.00808)),
            (28, CAR, Command(automatic=False, throttle=0.2, steer=0.3634)),
        ]
    else:
        cars = [vehicle(s=350, d=-0.1, v=28), vehicle("f1-4", s=350.7, d=3.2, v=28)]
        commands = [
            (0, c["entry"], Command(automatic=False, throttle=0.15)) for c in cars
        ]
        commands.append((32, CAR, Command(automatic=False, throttle=0.15, steer=0.15)))
    s = Session(MONZA, cars, kind="practice", weather={})
    s.schedule(commands)
    s.advance(25, sample_every=0)
    replay = Session.resume(saved(s))
    batch = s.advance(140, sample_every=3)
    assert batch == replay.advance(140, sample_every=3)
    inquiry = next(
        e
        for e in batch["events"]
        if e["kind"] == "investigation" and e["cause"] == reason
    )
    m = inquiry["measurements"]
    if scenario == "crowd":
        assert (
            inquiry["entry"] == CAR
            and m["prior_overlap_m"] > 2
            and m["room_at_edge_m"] < m["other_width_m"]
        )
    elif scenario == "brake":
        assert m["prior_brake"] < 0.15 and m["first_brake"] > 0.7
        assert m["approach_gap_m"] >= m["avoidance_distance_m"]
    else:
        assert m["room_at_edge_m"] > m["other_width_m"]
    assert any(
        e["kind"] == "steward-decision"
        and e["sequence"] == inquiry["sequence"]
        and e["cause"] == remedy
        for e in batch["events"]
    )


def test_unforced_loss_of_control_precedes_contact():
    cp = saved(
        Session(
            MONZA,
            [vehicle(s=350, d=-3, v=14), vehicle("f1-4", s=362, d=3, v=3)],
            kind="practice",
            weather={},
        )
    )
    cp["native"]["states"][CAR].update(heading=0.6, lateral_v=-4.0)
    s = Session.resume(cp)
    s.schedule([(0, entry, Command(automatic=False)) for entry in (CAR, "f1-4")])
    events = s.advance(160, sample_every=0)["events"]
    k = next(
        e
        for e in events
        if e["kind"] == "investigation" and e["cause"] == "loss-of-control-contact"
    )
    assert k["entry"] == CAR and k["measurements"]["prior_yaw_rad"] > 0.45
    assert any(
        e["kind"] == "steward-decision"
        and e["cause"] == "time"
        and e["sequence"] == k["sequence"]
        for e in events
    )


@pytest.mark.parametrize("interrupted_sc", [True, False])
def test_full_field_red_restart_with_lapped_cars_and_busy_pits(interrupted_sc):
    field = [
        opening_vehicle(e["id"])
        for e in SEASON_LINEUP["entries"].values()
        if e["championship"] == "f1"
    ]
    assert len(field) == 20
    cp = saved(Session(MONZA, field, kind="race", weather={}, distance_laps=10))
    n = cp["native"]
    n["tick"] = 2000
    if interrupted_sc:
        n["world"].update(
            mode=3, since=1950, sc_road=0, sc_s=340.0, sc_speed=12.0, gathered=True
        )
    # A local flooded cross-section stops an active SC. Nearby dry cells drain it.
    for cell in n["world"]["strips"][65]:
        cell[0] = 9.0
    pit = field[-1]["entry"]
    cfg = next(c for c in cp["config"]["field"] if c["entry"] == pit)["service"]
    for i, c in enumerate(field):
        st = n["states"][c["entry"]]
        laps = 3 if i < 16 else 2
        st.update(
            lap=laps,
            last_gate_index=laps,
            completed_laps=laps,
            last_gate=30.0 - i * 0.25,
        )
        st["driver_state"].update(started=True, position=i + 1)
    st = n["states"][pit]
    st.update(road=1, s=cfg["bay"], d=cfg["offset"], v=0.0)
    st["stop"].update(
        phase=3,
        entered=1900,
        started=1990,
        end=2060,
        driver_at=1995,
        wheels_at=2050,
        repair_at=2050,
    )
    st["stop"]["jobs"]["box"] = True
    sim = Session.resume(cp)
    # The order used for the restart is the last observed order, including lap deficits.
    original = [r["entry"] for r in sim.classification()]
    laps_before = {r["entry"]: r["laps"] for r in sim.classification()}
    original_clock = sim.race_control()["race_clock_s"]
    events = sim.advance(1, sample_every=0)["events"]
    assert sim.race_control()["mode"] == 5
    assert sim.race_control()["restart_order"] == original
    replay = Session.resume(saved(sim))
    visited = {5}
    for _ in range(1800):
        batch = sim.advance(10, sample_every=0)
        assert batch == replay.advance(10, sample_every=0)
        events.extend(batch["events"])
        rc = sim.race_control()
        mode = rc["mode"]
        if mode not in visited:
            replay = Session.resume(saved(sim))
            visited.add(mode)
        if mode in {5, 6}:
            assert rc["race_clock_s"] == pytest.approx(original_clock)
            assert [r["entry"] for r in sim.classification()] == original
            assert {r["entry"]: r["laps"] for r in sim.classification()} == laps_before
        if mode in {0, 3, 4}:
            break
    assert 6 in visited
    if interrupted_sc:
        assert mode in {3, 4} and not rc["safety_car"]["pit"]
        assert rc["train"] == [entry for entry in original if entry != pit]
    else:
        assert mode == 0 and rc["safety_car"]["pit"]
    assert not any(e["kind"] in {"lap", "penalty-served", "pit-exit"} for e in events)
    assert any(
        e["kind"] == "restart-signal"
        and e["cause"] == ("rolling" if interrupted_sc else "standing")
        for e in events
    )
    assert saved(sim)["native"]["states"][pit]["sport"]["pit_restart_hold"]
    for _ in range(100):
        batch = sim.advance(100, sample_every=0)
        assert batch == replay.advance(100, sample_every=0)
        if any(e["kind"] == "pit-exit" and e["entry"] == pit for e in batch["events"]):
            break
    else:
        pytest.fail("pit lane never reopened behind the field")
    assert sim.checkpoint()["native"] == replay.checkpoint()["native"]


@pytest.mark.parametrize("excluded", [False, True])
def test_next_eligible_leader_takes_flag_and_final_penalty_is_converted(excluded):
    track = load_layout(MONZA).track.ribbon(Road.circuit)
    cars = [vehicle(s=900, v=0), vehicle("f1-4", s=track.length - 0.6, v=25)]
    cp = saved(Session(MONZA, cars, kind="race", weather={}, distance_laps=4))
    n = cp["native"]
    n["tick"] = 10000
    a, b = [n["states"][c["entry"]] for c in cars]
    a.update(retired=True, lap=5, last_gate_index=5, completed_laps=3, last_gate=145.0)
    a["sport"].update(excluded=excluded, removed=True)
    b.update(lap=4, last_gate_index=4, completed_laps=3, last_gate=150.0)
    n["world"]["cases"] = [case_for("f1-4", "vsc-delta", 4)]
    s = Session.resume(cp)
    es = s.advance(15, sample_every=0)["events"]
    assert [e["entry"] for e in es if e["kind"] == "chequered"] == ["f1-4"]
    rows = s.classification()
    assert rows[0]["entry"] == "f1-4" and rows[0]["place"] == 1 and rows[0]["laps"] == 4
    assert rows[0]["adjusted_s"] == rows[0]["elapsed_s"] + 20
    assert rows[1]["status"] == ("disqualified" if excluded else "retired")
    assert rows == Session.resume(saved(s)).classification()


def test_terminal_red_uses_countback_and_outstanding_sanctions():
    cars = [
        vehicle(s=330, v=0),
        vehicle("f1-4", s=370, v=0),
        vehicle("f1-44", s=390, v=0),
    ]
    cp = saved(
        Session(MONZA, cars, kind="race", weather={}, water_mm=16, distance_laps=15)
    )
    cp["config"]["sporting_rules"]["max_suspension_s"] = 6.0
    n = cp["native"]
    n["tick"] = 8000
    for car, stamp, laps in zip(cars, [125.0, 121.0, 117.0], [5, 5, 4], strict=True):
        n["states"][car["entry"]].update(
            lap=laps, last_gate_index=laps, completed_laps=laps, last_gate=stamp
        )
        n["states"][car["entry"]]["sport"]["passages"] = [
            [laps - 1, stamp - 35.0, stamp - 35.0],
            [laps, stamp, stamp],
        ]
    n["world"]["cases"] = [
        case_for("f1-4", "pit-speed", 5, evidence={"excess_m_s": 8.0})
    ]
    sim = Session.resume(cp)
    sim.advance(150, sample_every=0)
    replay = Session.resume(saved(sim))
    batch = sim.advance(250, sample_every=0)
    assert replay.advance(250, sample_every=0) == batch
    assert sim.race_control()["ended_under_red"]
    rows = sim.classification()
    assert [r["entry"] for r in rows] == [CAR, "f1-4", "f1-44"]
    assert [r["laps"] for r in rows] == [4, 4, 4]
    assert rows[0]["elapsed_s"] == 90 and rows[1]["adjusted_s"] == 116
    assert len([e for e in batch["events"] if e["kind"] == "chequered"]) == 3
    assert not any(
        e["kind"] == "chequered" for e in sim.advance(80, sample_every=0)["events"]
    )


@pytest.mark.parametrize("entry", [CAR, "wec-6"])
def test_mandatory_passage_neutralised_at_entry_or_after_entry(entry):
    track = load_layout(MONZA).track
    cp = saved(
        Session(
            MONZA, [vehicle(entry, s=track.entry - 3, v=15)], kind="race", weather={}
        )
    )
    n = cp["native"]
    n["tick"] = 1500
    n["world"]["cases"] = [case_for(entry, "vsc-delta", 4)]
    st = n["states"][entry]
    st["stop"].update(phase=1, ready=1000)
    st["stop"]["jobs"]["box"] = True
    st["sport"].update(serving=1, service_kind=4)
    st["driver_state"]["started"] = True
    for green_entry in (False, True):
        current = deepcopy(cp)
        if not green_entry:
            current["native"]["world"].update(mode=1, since=1495)
        s = Session.resume(current)
        events = []
        for _ in range(80):
            part = s.advance(3, sample_every=0)["events"]
            events.extend(part)
            if any(e["kind"] == "pit-entry" for e in part):
                break
        assert any(e["kind"] == "pit-entry" for e in events)
        middle = saved(s)
        if green_entry:
            # Warning is declared after the entry loop recorded a green passage.
            middle["native"]["world"].update(mode=1, since=middle["native"]["tick"])
        s = Session.resume(middle)
        replay = Session.resume(saved(s))
        for _ in range(140):
            part = s.advance(50, sample_every=0)
            assert part == replay.advance(50, sample_every=0)
            events.extend(part["events"])
            if any(e["kind"] == "pit-exit" for e in part["events"]):
                break
        assert any(e["kind"] == "pit-exit" for e in events)
        assert sum(e["kind"] == "penalty-served" for e in events) == int(green_entry)
        assert sum(e["kind"] == "penalty-deferred" for e in events) == int(
            not green_entry
        )
        assert s.checkpoint()["native"]["world"]["cases"][0]["status"] == (
            2 if green_entry else 1
        )


def test_overdue_leader_is_disqualified_before_finish_line_decision():
    track = load_layout(MONZA).track.ribbon(Road.circuit)
    cp = saved(
        Session(
            MONZA,
            [
                vehicle(s=track.length - 1, v=28),
                vehicle("f1-4", s=track.length - 15, v=26),
            ],
            kind="race",
            distance_laps=4,
            weather={},
        )
    )
    n = cp["native"]
    n["tick"] = 5000
    for st in n["states"].values():
        st.update(lap=4, last_gate_index=4, completed_laps=3, last_gate=80.0)
        st["command"]["automatic"] = False
    n["world"]["cases"] = [case_for(CAR, "vsc-delta", 4, due=4)]
    s = Session.resume(cp)
    events = s.advance(60, sample_every=0)["events"]
    assert [e["entry"] for e in events if e["kind"] == "chequered"] == ["f1-4"]
    assert [(r["entry"], r["status"]) for r in s.classification()] == [
        ("f1-4", "finished"),
        (CAR, "disqualified"),
    ]


def test_penalty_hold_pauses_under_red_then_resumes_without_restarting_service():
    track = load_layout(MONZA).track
    cp = saved(Session(MONZA, [vehicle(s=track.entry, v=0)], kind="race", weather={}))
    c = cp["config"]["field"][0]
    n = cp["native"]
    n["tick"] = 1000
    n["world"]["cases"] = [case_for(CAR, "pit-speed", 5, evidence={"excess_m_s": 8.0})]
    st = n["states"][CAR]
    st.update(road=1, s=c["service"]["bay"], d=c["service"]["offset"], v=0.0)
    st["stop"].update(phase=2, entered=600, ready=650)
    st["stop"]["jobs"]["box"] = True
    st["sport"].update(serving=1, service_kind=5, hold_until=1150, hold_s=10)
    for cell in n["world"]["strips"][65]:
        cell[0] = 9.0
    s = Session.resume(cp)
    events = []
    modes = set()
    replay = Session.resume(saved(s))
    for _ in range(950):
        batch = s.advance(10, sample_every=0)
        assert replay.advance(10, sample_every=0) == batch
        mode = s.race_control()["mode"]
        if mode not in modes:
            replay = Session.resume(saved(s))
            modes.add(mode)
        events.extend(batch["events"])
        if any(e["kind"] == "penalty-served" for e in batch["events"]):
            break
    green = next(
        e["time_s"] for e in events if e["kind"] == "flag" and e["cause"] == "green"
    )
    release = next(e["time_s"] for e in events if e["kind"] == "pit-release")
    assert 3.0 <= release - green < 4.0
    assert not any(
        e["kind"] in {"pit-service-start", "penalty-deferred", "penalty-hold"}
        for e in events
    )
    assert sum(e["kind"] == "penalty-served" for e in events) == 1


def test_virtual_caution_escalates_on_a_real_recovery():
    track = load_layout(MONZA).track
    cars = [vehicle(s=track.exit - 50, v=18), vehicle("f1-4", s=330, v=0)]
    cp = saved(Session(MONZA, cars, kind="race", weather={}))
    n = cp["native"]
    n["tick"] = 1500
    n["world"].update(mode=1, since=1400, resume_at=1550)
    n["states"]["f1-4"]["retired"] = True
    s = Session.resume(cp)
    replay = Session.resume(saved(s))
    batch = s.advance(80, sample_every=0)
    assert replay.advance(80, sample_every=0) == batch
    flags = [e["cause"] for e in batch["events"] if e["kind"] == "flag"]
    assert "sc-deploy" in flags and "green" not in flags
    assert s.checkpoint()["native"]["world"]["resume_at"] == 0


def test_endurance_time_limit_expires_during_suspension():
    cp = saved(
        Session(
            MONZA,
            [vehicle("wec-6", v=0)],
            kind="race",
            duration_s=60,
            weather={},
            water_mm=16,
        )
    )
    cp["native"]["tick"] = 2800
    cp["native"]["states"]["wec-6"].update(
        completed_laps=2, lap=2, last_gate_index=2, last_gate=49.0
    )
    s = Session.resume(cp)
    events = s.advance(251, sample_every=0)["events"]
    assert s.race_control()["ended_under_red"] and s.race_control()["race_clock_s"] > 60
    assert [e["cause"] for e in events if e["kind"] == "chequered"] == ["red-countback"]
    assert s.classification()[0]["elapsed_s"] == 49.0


def test_previous_checkpoint_without_timing_reference_resumes():
    s = Session(MONZA, [vehicle()], kind="practice", weather={})
    s.advance(200, sample_every=0)
    cp = saved(s)
    cp.update(physics_revision=6)
    cp["native"]["version"] = 5
    sport = cp["native"]["states"][CAR]["sport"]
    for key in ("clean_times", "timing_gate", "suspended_progress", "forced_excursion"):
        sport.pop(key)
    for key in ("restart_order", "rolling_restart", "ended_under_red"):
        cp["native"]["world"].pop(key)
    resumed = Session.resume(cp)
    assert resumed.checkpoint()["native"]["states"][CAR]["sport"]["clean_times"] == []
    assert resumed.advance(150, sample_every=5)["rows"][CAR]


def test_last_retirement_ends_the_race_once_without_an_unearned_place():
    cp = saved(Session(MONZA, [vehicle(v=0)], kind="race", weather={}))
    cp["native"]["states"][CAR].update(retired=True)
    s = Session.resume(cp)
    events = s.advance(80, sample_every=0)["events"]
    assert sum(e["kind"] == "race-ended" for e in events) == 1
    assert (
        s.classification()[0]["place"] == 0
        and s.classification()[0]["status"] == "not-classified"
    )


def test_red_after_winner_finished_preserves_the_winning_passage():
    cars = [vehicle(s=480, v=0), vehicle("f1-4", s=380, v=0)]
    cp = saved(
        Session(MONZA, cars, kind="race", weather={}, water_mm=16, distance_laps=5)
    )
    n = cp["native"]
    n["tick"] = 9000
    n["world"]["chequered"] = 171.0
    for c, laps, t in [(cars[0], 5, 171.0), (cars[1], 4, 160.0)]:
        n["states"][c["entry"]].update(
            lap=laps, completed_laps=laps, last_gate_index=laps, last_gate=t
        )
    n["states"][CAR]["sport"].update(finish=171.0, finish_laps=5)
    s = Session.resume(cp)
    events = s.advance(50, sample_every=0)["events"]
    assert [e["entry"] for e in events if e["kind"] == "chequered"] == ["f1-4"]
    assert [(r["entry"], r["laps"], r["elapsed_s"]) for r in s.classification()] == [
        (CAR, 5, 171.0),
        ("f1-4", 4, 160.0),
    ]

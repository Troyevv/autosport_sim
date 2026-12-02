import json
from copy import deepcopy

import pytest

from . import components, service, storage
from .catalog import lineup_for
from .domain import RuleError
from .race import preparation, qualifying
from .race.practice_engineering import compare, correlate
from .race.session import Command, PitRequest, Session
from .statistics import facts as archive
from .statistics.models import Batch

MCLAREN = "team-mclaren-formula-1-team"
MONZA = "2025-f1-r16"


@pytest.fixture
def career(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSPORT_DATA_DIR", str(tmp_path))
    c = service.create(
        service.CareerInput(
            name="Испытания", role="manager", org=MCLAREN, series="f1", seed=42
        )
    )
    with storage.transaction() as db:
        state = storage.checkpoint(db, c["id"])
    world = lineup_for(state)
    event = next(e for e in world["events"] if e["id"] == MONZA)
    state["date"] = event["start"]
    return c["id"], state, world, event


def test_meeting_real_stops_replay_timing_and_sealed_grid(career):
    cid, state, world, event = career
    field = ["f1-1", "f1-4"]
    w = preparation.prepare(state, world, event, "manual", entries=field)
    for eid in field:
        car = w["entries"][eid]
        brief = car["brief"]
        assert (
            brief["engineer"] in state["people"]
            and brief["mechanic"] in state["people"]
        )
        assert len({r["priority"] for r in brief["opinions"]}) > 1
        if car["org"] == MCLAREN:
            with pytest.raises(RuleError):
                preparation.run_session(state, world, w, 5)
            preparation.decide(
                state,
                w,
                preparation.Decision(
                    event=MONZA, entry=eid, decision="approve", priority="pace"
                ),
            )
        else:
            assert car["control"] == "auto"
            with pytest.raises(RuleError):
                preparation.decide(
                    state,
                    w,
                    preparation.Decision(event=MONZA, entry=eid, decision="delegate"),
                )
    assert preparation.prepare(state, world, event, "manual") is w
    with pytest.raises(ValueError, match="published qualifying grid"):
        Session.for_event(state, MONZA, field, kind="race")
    assert len(set(v["brief"]["engineer"] for v in w["entries"].values())) == 2
    # The event bulletin for this integration fixture has one free practice before Q1.
    w["schedule"] = [w["schedule"][0], *w["schedule"][3:]]
    facts = preparation.run_session(state, world, w, 400)
    assert w["active"]
    restored = json.loads(json.dumps(w, allow_nan=False))
    other = deepcopy(state)
    other["race_preparation"][event["id"]] = restored
    uninterrupted = preparation.run_session(state, world, w, 1000)
    split = preparation.run_session(other, world, restored, 50)
    split += preparation.run_session(other, world, restored, 950)
    assert split == uninterrupted
    assert restored == w
    facts.extend(uninterrupted)
    assert w["stage"] == 1
    for row in w["entries"].values():
        assert row["jobs"][0]["status"] == "fitting"
        assert row["reports"][0]["hypothesis"] == row["jobs"][0]["setup"]
        assert any(
            lap["clean"] and lap["setup"] == row["jobs"][0]["setup"]
            for lap in row["reports"][0]["laps"]
        )
        if row["reports"][0]["decision"] == "worse":
            assert row["jobs"][-1]["status"] == "rollback" and row["setup"]["wing"] == 1
    while w["stage"] < len(w["schedule"]):
        facts.extend(preparation.run_session(state, world, w, 14400))
    assert w["grids"]["Q"] and w["locked"]
    assert any(f.data.kind == "entry-result" and f.data.adjusted_us for f in facts)
    assert not any(
        getattr(f.data, "code", None) in {"attack", "counterattack", "defence"}
        for f in facts
    )
    with storage.transaction(True) as db:
        for _ in range(2):
            for i in range(0, len(facts), 512):
                archive.record(db, cid, Batch(facts=facts[i : i + 512]))
        assert (
            db.execute(
                "SELECT count(*) FROM stat_laps WHERE career=?", (cid,)
            ).fetchone()[0]
            >= 2
        )
    eid = next(iter(w["locked"]))
    with pytest.raises(ValueError, match="Parc ferme"):
        Session.for_event(
            state, MONZA, [eid], kind="race", options={eid: dict(setup={"wing": 1.13})}
        )
    with pytest.raises(RuleError, match="закрытом парке"):
        components.install(
            state,
            world,
            components.Install(entry=eid, instance="spare"),
            w["entries"][eid]["org"],
        )
    assert all(
        "samples" not in r for r in preparation.view(state, MONZA)["entries"].values()
    )
    assert all(
        row["org"] == MCLAREN
        for row in preparation.view(state, MONZA)["entries"].values()
    )


def test_wet_abstention_component_identity_and_measured_residual():
    a = dict(
        clean=True,
        wet=False,
        driver="driver-a",
        compound="slick",
        fuel=12.0,
        asphalt=29.0,
        traffic=0.12,
        seconds=95.0,
        session="A",
        lift_area=2.0,
        bands={"lift_area": {"7": 2.0}},
        setup={"wing": 1.0},
        manifest={"floor": "serial-a"},
    )
    b = dict(
        a,
        seconds=94.5,
        session="B",
        lift_area=2.5,
        bands={"lift_area": {"7": 2.5}},
        manifest={"floor": "serial-b"},
    )
    pair = dict(
        report="tunnel-1",
        method="tunnel",
        metric="lift_area_m2",
        axis="floor",
        a="serial-a",
        b="serial-b",
        predicted=0.2,
        uncertainty=0.02,
    )
    assert compare(a, b) == "better" and compare(b, a) == "worse"
    assert correlate(pair, a, b)["residual"] == pytest.approx(0.3)
    for contaminated in [
        dict(b, wet=True),
        dict(b, fuel=35),
        dict(b, driver="sub"),
        dict(b, manifest=a["manifest"]),
    ]:
        assert correlate(pair, a, contaminated)["status"] == "inconclusive"


def test_sporting_formats_tied_time_and_class_progression():
    order = qualifying.classify(
        {
            "slow": [[96000000, 200]],
            "early": [[95000000, 190]],
            "late": [[95000000, 191]],
            "none": [],
        }
    )
    assert [r["entry"] for r in order] == ["early", "late", "slow", "none"]
    stages = qualifying.schedule(dict(series="wec", kind="round", format="6h"))
    hyper = [s for s in stages if s["category"] == "Hypercar"]
    entries = {
        str(i): dict(category="Hypercar" if i < 13 else "LMGT3") for i in range(25)
    }
    times = {
        e: [[90000000 + int(e), 100000000]]
        for e in qualifying.admitted(hyper[0], entries, None)
    }
    promoted = qualifying.admitted(
        hyper[1], entries, dict(stage=hyper[0], order=qualifying.classify(times))
    )
    assert promoted == list(map(str, range(10)))
    assert [
        s["name"]
        for s in qualifying.schedule(dict(kind="round", series="f1", format="sprint"))
    ] == ["FP1", "SQ1", "SQ2", "SQ3", "Q1", "Q2", "Q3"]


def test_native_forbids_setup_order_in_qualifying():
    from .race.vehicles import opening_vehicle

    s = Session(
        "monza:gp", [opening_vehicle("f1-1")], kind="qualifying", pit_release=True
    )
    with pytest.raises(ValueError):
        s.schedule([(0, "f1-1", Command(service=PitRequest(wing=1.08)))])


@pytest.mark.parametrize(
    ("axis", "metric", "methods"),
    [
        ("rear-wing", "lift_area_m2", ("cfd", "tunnel")),
        ("engine", "power_kw", ("bench",)),
    ],
)
def test_physical_candidate_uses_existing_lab_reports_and_stock(
    career, axis, metric, methods, monkeypatch
):
    # The numerical correlation fixture uses a dry test window. A separate
    # physical integration below covers interruption by a moving weather front.
    factory = Session.for_event.__func__

    def dry(cls, *args, **kwargs):
        return factory(cls, *args, **kwargs, weather={})

    monkeypatch.setattr(Session, "for_event", classmethod(dry))
    from .components.registry import register_instance, register_revision
    from .race import practice_engineering as engineers

    _, state, world, event = career
    eid = "f1-4"
    entry = world["entries"][eid]
    before = components.mounting(state, eid)[axis]
    drawing = components.spec(state, before)
    parameters = dict(drawing["parameters"])
    parameters[metric] *= 1.2
    mechanic = components.specialists(state, world, entry)["chief-mechanic"]
    spec = register_revision(
        state,
        parent=drawing["id"],
        version=9,
        title="Испытательное крыло",
        parameters=parameters,
        life_m=drawing["life_m"],
        visual=None,
        author=mechanic,
        reference="paired-drawing",
        refinement=True,
    )
    state["components"]["admissions"].setdefault(drawing["regulation"], []).append(spec)
    register_instance(
        state,
        instance="accepted-candidate",
        version=spec,
        org=entry["org"],
        reference="factory-acceptance",
    )
    from .development.physics import measure

    assembly = {
        k: components.spec(state, serial)["id"]
        for k, serial in components.mounting(state, eid).items()
    }
    for method in methods:
        key = f"{method}-measurement"
        project = state["development"]["projects"][key] = dict(
            id=key,
            axis=axis,
            org=entry["org"],
            method=method,
            baseline=drawing["id"],
            candidate=spec,
            assembly=assembly,
            entry=eid,
            commissioned=state["date"],
            status="complete",
        )
        project["report"] = measure(state, project, 82)
    w = preparation.prepare(state, world, event, "manual", entries=[eid])
    r = w["entries"][eid]
    assert len(r["brief"]["lab"]) == len(methods)
    preparation.decide(
        state,
        w,
        preparation.Decision(
            event=MONZA, entry=eid, priority="development", decision="approve"
        ),
    )
    preparation.run_session(state, world, w, 3600)
    assert w["history"][0]["stage"]["variant"] == "a"
    assert components.mounting(state, eid)[axis] == before
    facts = preparation.run_session(state, world, w, 3600)
    assert {f.data.method for f in facts if f.data.kind == "track-comparison"} == set(
        methods
    )
    assert components.mounting(state, eid)[axis] == "accepted-candidate"
    assert components.condition(state, "accepted-candidate")["distance_m"] > 0
    assert r["jobs"][0]["mechanic"] == mechanic and r["jobs"][0]["seconds"] > 0
    assert {o["method"] for o in r["correlations"]} == set(methods)
    assert all("residual" in o for o in r["correlations"])
    assert not engineers.lab_pairs(state, world, entry)


def test_rain_interrupts_real_test_and_preserves_crew_preferences(career, monkeypatch):
    from .race import session as engine

    _, state, world, _ = career
    event = next(e for e in world["events"] if e["id"] == "wec-prologue")
    state["date"] = event["start"]
    eid = "wec-10"
    w = preparation.prepare(state, world, event, "auto", entries=[eid])
    r = w["entries"][eid]
    assert len(r["brief"]["crew"]) == 3
    assert len({d["preference"] for d in r["brief"]["crew"].values()}) > 1
    original = engine.Session.for_event.__func__

    def wet(cls, *args, **kwargs):
        return original(
            cls,
            *args,
            **kwargs,
            water_mm=3.0,
            weather=dict(
                fronts=[
                    dict(
                        start_s=0.0,
                        end_s=3600.0,
                        centre=0.5,
                        radius=0.8,
                        drift_m_s=0.0,
                        rain_mm_h=24.0,
                    )
                ]
            ),
        )

    monkeypatch.setattr(engine.Session, "for_event", classmethod(wet))
    preparation.run_session(state, world, w, 14400)
    assert any(lap["wet"] for lap in r["reports"][0]["laps"])
    assert not r["jobs"]
    assert r["reports"][0]["decision"] in {
        "rain-interrupted",
        "time-limit",
        "no-clean-lap",
    }


def test_career_receipt_archive_and_own_team_projection(career):
    from .statistics import telemetry
    from .statistics.models import RecordingPolicy

    cid, state, world, event = career
    with storage.transaction(True) as db:
        storage.store(db, cid, state)
        telemetry.configure(db, cid, RecordingPolicy(period_us=1000000, archive_days=2))

    def command(action, rev, key, **payload):
        return service.Command(
            command_id=key,
            revision=rev,
            action=action,
            practice=dict(event=event["id"], **payload),
        )

    service.execute(cid, command("practice-briefing", 0, "meeting", mode="auto"))
    step = command("practice-run", 1, "first-five", seconds=5)
    service.execute(cid, step)
    service.execute(cid, step)
    with storage.transaction() as db:
        restored = storage.checkpoint(db, cid)
        w = restored["race_preparation"][event["id"]]
        assert restored["revision"] == 2 and w["active"]["tick"] == 250
        assert storage.receipts(db, cid)[-1]["practice"] == step.practice
        channels = telemetry.read(
            db,
            cid,
            session=w["active"]["id"],
            car=world["entries"]["f1-4"]["car"],
            channel="speed_m_s",
            start_us=0,
            end_us=6000000,
        )
        assert len(channels["blocks"][0]["values"]) == 5


def test_engineering_sensors_and_crew_compromise():
    from .race import practice_timing as timing
    from .race.practice_engineering import hypothesis
    from .race.session import CHANNELS, INDEX

    row = [0.0] * len(CHANNELS)
    row[INDEX["speed_m_s"]] = 45
    poisoned = row.copy()
    for key in ("wake", "downforce_n", "fl_mu"):
        poisoned[INDEX[key]] = 789

    def projected(raw):
        field = {"car": [raw]}
        gaps = timing.headways(field, 3500)
        return list(timing.capture(field["car"], "car", {}, gaps))

    assert projected(row) == projected(poisoned)
    brief = dict(
        engineer="e", mechanic="m", competence=100, crew={"a": {"preference": 70}}
    )
    report = dict(
        feedback=dict(driver="a", preference=70, quality=100, balance=0.1),
        straight_fraction=0.2,
        session="FP",
        lap=2,
    )
    setup, plan = dict(wing=1, bias=0.57), {"priority": "adaptation"}
    assert hypothesis(brief, setup, report, plan)["wing"] > 1
    brief["crew"]["b"] = {"preference": 10}
    assert hypothesis(brief, setup, report, plan)["wing"] < 1


def test_sporting_no_time_reverse_and_first_round_review():
    first = qualifying.stage("Q1", 18, grid="Q", advance=1) | {"series": "f1"}
    rows = qualifying.classify(
        {"a": [[100, 1]], "b": [[107, 3]], "c": [[108, 2]], "d": []}
    )
    review = qualifying.admission_review(first, rows, False)
    assert review == {"c": "107-percent", "d": "no-time"}
    class_heat = qualifying.stage("Hypercar-Q", 30, grid="Hypercar") | {"series": "wec"}
    class_review = qualifying.admission_review(class_heat, rows, False)
    assert class_review == {"d": "no-time"}
    assert qualifying.grids(
        "wec", [dict(stage=class_heat, order=rows, admission_review=class_review)]
    )["race"] == ["a", "b", "c"]
    assert qualifying.admission_review(first, rows, True) == {"d": "no-time"}
    assert qualifying.grids(
        "f1", [dict(stage=first, order=rows, admission_review=review)]
    )["Q"] == ["a", "b"]
    assert qualifying.grids("f2", [dict(stage=first | {"grid": "Q1"}, order=rows)])[
        "sprint"
    ] == ["c", "b", "a", "d"]


def test_car_returns_after_missing_a_heat(career):
    from math import exp

    _, state, world, event = career
    eid, other = "f1-4", "f1-1"
    w = preparation.prepare(state, world, event, "auto", entries=[eid, other])
    w["entries"][eid]["handover"] = dict(at_s=36000, energy=10.0, coolant=90.0)
    previous = Session.for_event(
        state, MONZA, [other], kind="qualifying", weekend_start_s=37000
    )
    resumed = Session.for_event(
        state,
        MONZA,
        [eid],
        kind="qualifying",
        weekend_start_s=38000,
        previous_session=previous,
    )
    start = resumed._config["field"][0]["start"]
    assert start["energy"] == 10.0
    assert start["coolant"] == pytest.approx(22 + 68 * exp(-2000 / 1200))


def test_mechanics_replace_unserviceable_stock_before_release(career):
    _, state, world, event = career
    eid = "f1-4"
    w = preparation.prepare(state, world, event, "auto", entries=[eid])
    car = w["entries"][eid]
    mounted = components.mounting(state, eid)
    spare = car["plan"]["tyre_sets"][0]
    broken = mounted["tyre"]
    assert components.spec(state, spare)["id"] == components.spec(state, broken)["id"]
    state["components"]["condition"][broken] = dict(
        distance_m=40, wear_ppm=1000000, damaged=True
    )
    preparation.run_session(state, world, w, 5)
    job = car["jobs"][-1]
    assert job["instance"] == spare and job["removed"] == broken
    assert job["release_s"] > 5
    cp = w["active"]["checkpoint"]
    service = cp["config"]["field"][0]["service"]
    native = cp["native"]["states"][eid]
    assert native["stop"]["crew_fatigue"] > service["fatigue"]
    assert native["distance"] == pytest.approx(0, abs=0.1)


def test_multiclass_practice_records_one_session_with_two_regulations(career):
    cid, state, world, _ = career
    event = next(e for e in world["events"] if e["id"] == "2025-wec-r04")
    state["date"] = event["start"]
    entries = ["wec-10", "wec-5"]
    w = preparation.prepare(state, world, event, "auto", entries=entries)
    facts = preparation.run_session(state, world, w, 10)
    ctx = preparation.contexts_for(world, Session.resume(w["active"]["checkpoint"]))
    assert len({c.technical_regulation for c in ctx.values()}) == 2
    with storage.transaction(True) as db:
        for c in ctx.values():
            archive.bind_context(db, cid, "simulation", c)
        archive.record(db, cid, Batch(facts=facts))
        assert (
            db.execute(
                "SELECT count(*) FROM stat_session WHERE career=?", (cid,)
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM stat_entry WHERE career=?", (cid,)
            ).fetchone()[0]
            == 2
        )

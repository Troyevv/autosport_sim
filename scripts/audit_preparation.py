"""Reproduce weekend preparation or compare pit-wall competence on an identical career."""

import argparse
import json
import os
import sys
import tempfile
from contextlib import nullcontext
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import service, storage
from backend.catalog import lineup_for
from backend.race import preparation
from backend.race.session import Session


def evaluate(event_id, seed, entries, competence, practice_only):
    cid = service.create(
        service.CareerInput(
            name="Аудит",
            role="manager",
            org="team-mclaren-formula-1-team",
            series="f1",
            seed=seed,
        )
    )["id"]
    with storage.transaction() as db:
        state = storage.checkpoint(db, cid)
    world = lineup_for(state)
    event = next(e for e in world["events"] if e["id"] == event_id)
    state["date"] = event["start"]
    w = preparation.prepare(state, world, event, "auto", entries=entries)
    if competence is not None:
        for car in w["entries"].values():
            car["brief"]["competence"] = competence
    stages = []
    while w["stage"] < len(w["schedule"]):
        stage = w["schedule"][w["stage"]]
        if practice_only and stage["kind"] == "qualifying":
            break
        facts = preparation.run_session(state, world, w, 14400)
        if w["active"]:
            continue
        heat = w["history"][-1]
        stages.append(
            dict(
                name=stage["name"],
                entered=len(heat["order"]),
                timed=sum(bool(r["times"]) for r in heat["order"]),
                fastest_us=min(
                    (r["times"][0][0] for r in heat["order"] if r["times"]),
                    default=None,
                ),
                wet=any(
                    lap["wet"]
                    for r in w["entries"].values()
                    for q in r["reports"][-1:]
                    if q["session"].endswith("/" + stage["name"])
                    for lap in q["laps"]
                ),
                withdrawals=stage.get("withdrawals", {}),
                no_time={
                    item["entry"]: dict(
                        laps=[
                            lap.get("invalid_reason", "no-valid-crossing")
                            for lap in w["entries"][item["entry"]]["reports"][-1][
                                "laps"
                            ]
                        ],
                        retirement=w["entries"][item["entry"]]["reports"][-1].get(
                            "retirement"
                        ),
                    )
                    for item in heat["order"]
                    if not item["times"]
                },
                events=len(facts),
                review=heat.get("stewards", {}),
            )
        )
    cars = {
        eid: dict(
            engineer=row["brief"]["engineer"],
            approved=row.get("approved"),
            experiments=row["experiments"],
            withdrawal=row["withdrawal"],
        )
        for eid, row in w["entries"].items()
    }
    if competence is not None:
        for eid, result in cars.items():
            row = w["entries"][eid]
            observation = next(
                (
                    lap
                    for report in row["reports"]
                    for lap in report["laps"]
                    if lap["clean"] and not lap["wet"]
                ),
                None,
            )
            if observation:
                result["comparison"] = compare_designs(
                    w["layout"], eid, seed, row["brief"], observation
                )
    race_starters = None
    race_grid = {"f1": "Q", "f2": "Q1", "f3": "Q1", "wec": "race"}.get(event["series"])
    if race_grid and w["grids"].get(race_grid):
        if any(preparation.eligible(state, eid) for eid in w["grids"][race_grid]):
            race = Session.for_event(state, event_id, kind="race", grid_id=race_grid)
            race_starters = [
                car["entry"] for car in race.checkpoint()["config"]["field"]
            ]
        else:
            race_starters = []
    return dict(
        race_starters=race_starters,
        event=event_id,
        seed=seed,
        competence=competence,
        stages=stages,
        cars=cars,
        grids=w["grids"],
    )


def measured_lap(layout, eid, seed, setup):
    from backend.race.vehicles import opening_vehicle

    trial = Session(
        layout, [opening_vehicle(eid, setup=setup)], kind="test", seed=seed, weather={}
    )
    # The same two flying laps are measured after the initial warm-up crossing.
    crossings = []
    for _ in range(160):
        batch = trial.advance(250, sample_every=250)
        for event in batch["events"]:
            if event["kind"] == "lap":
                crossings.append(event["elapsed_s"])
        if len(crossings) >= 3:
            return sum(crossings[1:3]) / 2
    return None


def compare_designs(layout, eid, seed, brief, observation):
    """Common measured A/B library. Neither engineer sees the held-out laps."""
    from backend.race import practice_engineering as engineers

    initial = engineers.SETUP_DEFAULTS
    trial_seed = seed + 100
    control = measured_lap(layout, eid, trial_seed, initial)
    if control is None:
        return None
    history = []
    for axis, step in {"wing": 0.04, "bias": 0.015, "cooling": 0.06}.items():
        for direction in (-1, 1):
            value = initial[axis] + direction * step
            result = measured_lap(
                layout, eid, trial_seed, dict(initial, **{axis: value})
            )
            if result is None:
                continue
            delta = result - control
            history.append(
                dict(
                    axis=axis,
                    driver=observation["driver"],
                    compound=observation["compound"],
                    verdict="better"
                    if delta < -0.15
                    else "worse"
                    if delta > 0.15
                    else "unresolved",
                    delta_s=delta,
                    **{"from": initial[axis], "to": value},
                )
            )
    proposed = (
        engineers.hypothesis(brief, initial, observation, {"priority": "pace"}, history)
        or initial
    )
    return dict(
        training_seed=trial_seed,
        trials=history,
        proposed=proposed,
        control_s=measured_lap(layout, eid, seed, initial),
        proposed_s=measured_lap(layout, eid, seed, proposed),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--entry", action="append")
    parser.add_argument("--competence", type=int, choices=range(101), metavar="0..100")
    parser.add_argument("--practice-only", action="store_true")
    parser.add_argument(
        "--dry", action="store_true", help="Use a controlled dry weather fixture"
    )
    args = parser.parse_args()
    factory = Session.for_event.__func__

    def dry_session(cls, *arguments, **kwargs):
        return factory(cls, *arguments, **kwargs, weather={})

    weather = (
        patch.object(Session, "for_event", classmethod(dry_session))
        if args.dry
        else nullcontext()
    )
    with tempfile.TemporaryDirectory() as directory, weather:
        os.environ["AUTOSPORT_DATA_DIR"] = directory
        print(
            json.dumps(
                evaluate(
                    args.event,
                    args.seed,
                    args.entry,
                    args.competence,
                    args.practice_only,
                ),
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()

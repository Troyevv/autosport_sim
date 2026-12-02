"""2025 timing bulletins. All times and all promotions use crossings from the native field."""

from itertools import zip_longest


def schedule(event):
    series = event["series"]
    if event["kind"] == "testing":
        return [stage("Test", 4 * 60, kind="test")]
    practice = {
        "f1": [60] * (1 if event["format"] == "sprint" else 3),
        "f2": [45],
        "f3": [45],
        "dtm": [55, 55],
        "wec": [90, 90, 60],
        "freca": [50, 50],
        "f4-it": [40, 40],
        "f4-gb": [40, 40],
        "f4-es": [40],
    }[series]
    if event["kind"] == "invitational":
        practice = practice[:1]
    stages = [
        stage(f"FP{i}", minutes, kind="practice")
        for i, minutes in enumerate(practice, 1)
    ]
    if series == "f1":
        for group, minutes in (
            [("SQ", (12, 10, 8))] if event["format"] == "sprint" else []
        ) + [("Q", (18, 15, 12))]:
            for i, duration in enumerate(minutes):
                stages.append(
                    stage(
                        group + str(i + 1), duration, grid=group, advance=(15, 10, 0)[i]
                    )
                )
    elif series == "wec":
        le_mans = event["format"] == "24h"
        for category in ("LMGT3", "Hypercar"):
            grid = category
            phases = (
                [
                    ("Q", 30, 12 if category == "LMGT3" else 15),
                    ("H1", 20, 8 if category == "LMGT3" else 10),
                    ("H2", 15, 0),
                ]
                if le_mans
                else [("Q", 12, 10), ("Hyperpole", 10, 0)]
            )
            for name, minutes, take in phases:
                stages.append(
                    stage(
                        f"{category}-{name}",
                        minutes,
                        grid=grid,
                        category=category,
                        advance=take,
                    )
                )
    elif (
        (series == "dtm" and event.get("track_id") == "norisring")
        or (series == "f4-it" and event.get("format") in {"groups", "final"})
        or series == "freca"
        or (series in {"f2", "f3"} and event["track_id"] == "circuit-de-monaco")
    ):
        for i in range(2 if series in {"freca", "dtm", "f4-it"} else 1):
            for group in range(2):
                stages.append(
                    stage(
                        f"Q{i + 1}-{'AB'[group]}",
                        15
                        if series in {"freca", "f4-it"}
                        else 20
                        if series == "dtm"
                        else 16,
                        grid=f"Q{i + 1}",
                        group=group,
                    )
                )
    else:
        minutes = {
            "f2": [30],
            "f3": [30],
            "dtm": [20, 20],
            "f4-es": [20, 20],
            "f4-gb": [20],
            "f4-it": [15, 15],
        }[series]
        for i, limit in enumerate(minutes, 1):
            stages.append(stage(f"Q{i}", limit, grid=f"Q{i}"))
    for heat in stages:
        heat["format"] = event.get("format") or event["kind"]
        heat["series"] = series
        heat["track"] = event.get("track_id")
    return stages


def stage(
    name, minutes, *, kind="qualifying", grid=None, category=None, advance=0, group=None
):
    return dict(
        name=name,
        kind=kind,
        seconds=minutes * 60,
        grid=grid,
        category=category,
        advance=advance,
        group=group,
    )


def admitted(stage, entries, previous, *, practice_order=()):
    ids = sorted(
        e
        for e, row in entries.items()
        if not stage["category"] or row["category"] == stage["category"]
    )
    if stage["group"] is not None:
        if stage.get("series") in {"f2", "f3"}:
            # Monaco's two groups separate odd and even competition numbers.
            return [
                eid
                for eid in ids
                if int(entries[eid]["number"]) % 2 == (1 - stage["group"])
            ]
        ranked = [eid for eid in practice_order if eid in ids]
        ranked.extend(eid for eid in ids if eid not in ranked)
        return ranked[stage["group"] :: 2]
    if (
        previous
        and previous["stage"]["advance"]
        and previous["stage"]["grid"] == stage["grid"]
    ):
        return [r["entry"] for r in previous["order"] if r["times"]][
            : previous["stage"]["advance"]
        ]
    return ids


def classify(results):
    def key(row):
        return (
            (*row["times"][0], row["entry"])
            if row["times"]
            else (float("inf"), 0, row["entry"])
        )

    return sorted(
        (dict(entry=e, times=sorted(times)) for e, times in results.items()), key=key
    )


def admission_review(stage, order, wet):
    """Keep first-round non-qualifiers pending an explicit sporting decision."""
    if stage.get("series") == "wec" and stage["name"].endswith("-Q"):
        return {eid: "did-not-start" for eid in stage.get("withdrawals", {})} | {
            row["entry"]: "no-time" for row in order if not row["times"]
        }
    if stage.get("series") != "f1" or stage["name"] not in {"Q1", "SQ1"}:
        return {}
    best = next((row["times"][0][0] for row in order if row["times"]), None)
    pending = {eid: "did-not-start" for eid in stage.get("withdrawals", {})}
    for place, row in enumerate(order, 1):
        if not row["times"]:
            pending[row["entry"]] = "no-time"
        elif (
            not wet
            and place > stage["advance"]
            and row["times"][0][0] * 100 > best * 107
        ):
            pending[row["entry"]] = "107-percent"
    return pending


def stewards(stage, referrals, entries, runs):
    """Exceptional admission is separate from the clock and cannot promote a driver to Q2."""
    decisions = {}
    for eid, referral in referrals.items():
        category = entries[eid]["category"]
        run = runs.get(eid, {})
        withdrawal = stage.get("withdrawals", {}).get(eid)
        interrupted = run.get("retirement") or any(
            lap["wet"] for lap in run.get("laps", [])
        )
        evidence = []
        for prior in entries[eid]["reports"]:
            if "/FP" not in prior["session"]:
                continue
            times = [lap["seconds"] for lap in prior["laps"] if lap["timed"]]
            peers = [
                lap["seconds"]
                for other, row in entries.items()
                if other != eid and row["category"] == category
                for report in row["reports"]
                if report["session"] == prior["session"]
                for lap in report["laps"]
                if lap["timed"]
            ]
            if times and peers:
                evidence.append(
                    (
                        min(times) / min(peers),
                        prior["session"],
                        min(times),
                        min(peers),
                        max(peers),
                    )
                )
        best = min(evidence, default=None)
        # Discretion in this simulation requires an interruption and demonstrated
        # representative pace in the same class and practice session.
        supported = best and (
            best[0] <= 1.07 if stage["series"] == "f1" else best[2] <= best[4]
        )
        decisions[eid] = dict(
            status="admitted-at-rear" if interrupted and supported else "not-admitted",
            reason=referral,
            interruption=withdrawal
            or run.get("retirement")
            or ("wet" if interrupted else None),
            evidence=best[1] if best else None,
            seconds=best[2] if best else None,
            reference_s=best[3] if best else None,
        )
    return decisions


def grids(series, history):
    grids = {}
    for heat in history:
        stage = heat["stage"]
        if stage["kind"] != "qualifying":
            continue
        grid = stage["grid"]
        order = [
            r
            for r in heat["order"]
            if r["entry"] not in heat.get("admission_review", {})
        ]
        previous = grids.get(grid, [])
        if stage["group"] == 1:
            groups = sorted(
                (previous, order),
                key=lambda g: next(
                    (r["times"][0][0] for r in g if r["times"]), float("inf")
                ),
            )
            combined = [r for pair in zip_longest(*groups) for r in pair if r]
            grids[grid] = sorted(combined, key=lambda r: not r["times"])
        else:
            advanced = {r["entry"] for r in order}
            prior = {r["entry"]: i for i, r in enumerate(previous)}
            order = sorted(
                order,
                key=lambda r: (
                    not r["times"],
                    prior.get(r["entry"], len(prior)) if not r["times"] else 0,
                ),
            )
            grids[grid] = order + [r for r in previous if r["entry"] not in advanced]
    result = {k: [r["entry"] for r in rows] for k, rows in grids.items()}
    if series in {"f2", "f3", "f4-gb"} and "Q1" in result:
        grid = result["Q1"]
        reverse = min(
            10 if series == "f2" else 12, sum(bool(r["times"]) for r in grids["Q1"])
        )
        result["sprint" if series != "f4-gb" else "R2"] = (
            grid[:reverse][::-1] + grid[reverse:]
        )

    def second_times(rows):
        return [
            r["entry"] for r in classify({r["entry"]: r["times"][1:2] for r in rows})
        ]

    if "Q1" in grids:
        first = result["Q1"]
        if series == "f4-gb":
            result.update(R1=second_times(grids["Q1"]), R3=first)
            if history[-1]["stage"].get("format") == "invitational":
                result["R2"] = first
                del result["R3"]
        elif series == "f4-es":
            result.update(R1=first, R2=second_times(grids["Q1"]))
            if "Q2" in grids:
                result["R3"] = result["Q2"]
        elif series == "f4-it" and "Q2" in grids:
            paired = {}
            for q in ("Q1", "Q2"):
                for r in grids[q]:
                    paired.setdefault(r["entry"], []).extend(r["times"])
            ranked = classify(paired)
            if history[-1]["stage"].get("format") in {"groups", "final"}:
                seeded = [r["entry"] for r in ranked]
                for label, excluded in (("B/C", 0), ("A/B", 2), ("A/C", 1)):
                    result[label] = [
                        eid for i, eid in enumerate(seeded) if i % 3 != excluded
                    ]
            else:
                result.update(R1=first, R2=result["Q2"], R3=second_times(ranked))
        elif series in {"dtm", "freca"}:
            result["R1"] = first
            if "Q2" in grids:
                result["R2"] = result["Q2"]
    for heat in history:
        grid = heat["stage"]["grid"]
        grants = [
            (r["seconds"], eid)
            for eid, r in heat.get("stewards", {}).items()
            if r["status"] == "admitted-at-rear"
        ]
        if grants:
            result[grid].extend(
                eid for _, eid in sorted(grants) if eid not in result[grid]
            )
    if series == "wec":
        result["race"] = result.get("Hypercar", []) + result.get("LMGT3", [])
    return result


def published_grids(series, history, remaining):
    pending = {stage["grid"] for stage in remaining if stage["kind"] == "qualifying"}
    aliases = dict(
        sprint={"Q1"}, R1={"Q1"}, R2={"Q2"}, R3={"Q1", "Q2"}, race={"Hypercar", "LMGT3"}
    )
    if series in {"f4-gb", "f4-es"}:
        aliases["R2"] = {"Q1"}
    if series == "f4-gb":
        aliases["R3"] = {"Q1"}
    return {
        name: entries
        for name, entries in grids(series, history).items()
        if not (aliases.get(name, {name}) & pending)
    }

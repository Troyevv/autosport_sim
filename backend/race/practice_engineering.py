"""The engineers' notebook. Inputs are signed observations, staff profiles and public timing."""

from math import sqrt
from statistics import mean, median, pstdev
from hashlib import sha256

from .. import components, personal_engineering, personnel, teamwork
from .vehicles import CLASSES


PRIORITIES = ("pace", "points", "resource", "development", "adaptation", "rival")
TARGET_LAPS = dict(pace=1, points=2, resource=4, development=2, adaptation=2, rival=1)


def lab_pairs(state, world, entry):
    """Only signed test reports and released, available stock enter the A/B shortlist."""
    records = [
        p
        for p in state.get("development", {}).get("projects", {}).values()
        if p["org"] == entry["org"]
        and p.get("method") in {"cfd", "bench", "tunnel"}
        and p.get("report")
        and p["baseline"] != p["candidate"]
    ]
    if not records:
        return []
    fitted = components.mounting(state, entry["id"])
    stock = components.stockroom(state, world, entry)
    pairs = []
    for p in records:
        axis, result = p["axis"], p["report"]
        before = fitted.get(axis)
        if not before or components.spec(state, before)["id"] != p["baseline"]:
            continue
        after = next(
            (s for s in stock if components.spec(state, s)["id"] == p["candidate"]),
            None,
        )
        if after:
            pairs.append(
                dict(
                    report=p["id"],
                    method=p["method"],
                    axis=axis,
                    a=before,
                    b=after,
                    drawing_a=p["baseline"],
                    drawing_b=p["candidate"],
                    metric=result["metric"],
                    predicted=result["difference"],
                    uncertainty=result["uncertainty"],
                )
            )
    return sorted(pairs, key=lambda pair: pair["report"])


def driver_grade(person, world):
    if grade := person.get("credentials", {}).get("fia_grade"):
        return grade
    # Opening fictional LMGT3 crews reserve one Bronze and one Silver seat.
    # Derive the opening grade by person identity, never by their current appointment.
    for original in world["entries"].values():
        if original["category"] == "LMGT3" and person["id"] in original["crew"]:
            return ("bronze", "silver", "gold")[
                min(2, original["crew"].index(person["id"]))
            ]
    return None


def minutes(state, world, entry, duty, track, prior, rivals):
    org, day = entry["org"], state["date"]
    engineer = duty["engineer"]
    staff = components.specialists(state, world, entry)
    staff["race-engineer"] = engineer
    for seat in world["assignments"].values():
        if (
            seat["position"] in {"analyst", "strategist"}
            and seat["org"] == org
            and seat["series"] in (None, entry["championship"])
        ):
            staff[seat["position"]] = personal_engineering.working_person(
                state, seat, day
            )
    mounted = components.mounting(state, entry["id"])
    condition = {
        k: components.condition(state, serial) for k, serial in mounted.items()
    }
    wear = max(c["wear_ppm"] for c in condition.values()) / 1e6
    mandate = state["mandates"].get(org, {}).get("goal")
    pairs = lab_pairs(state, world, entry)
    reserve = components.stockroom(state, world, entry)
    tyres = [s for s in reserve if components.spec(state, s)["slot"] == "tyre"]
    drivers = {}
    for pid in duty["drivers"]:
        person = state["people"][pid]
        interaction = (
            teamwork.professional_action(
                state, world, ("feedback", pid, engineer, org), day
            )
            if engineer
            else {}
        )
        drivers[pid] = dict(
            grade=driver_grade(person, world),
            preference=person.get("preferences", {}).get("Баланс", 50),
            response=person.get("preferences", {}).get("Отклик на поворот", 50),
            quality=interaction.get("quality", 0),
            fatigue=person["fatigue"],
        )
    opinions = []
    for role, pid in staff.items():
        if not pid:
            continue
        person = state["people"][pid]
        skills = personnel.evaluate(person, world, day)["values"]
        competence = round(mean(skills.values()))
        view = "pace"
        reason = "короткая серия для замера темпа"
        if role == "reliability" or (
            role == "chief-mechanic" and (wear > 0.25 or not tyres)
        ):
            view, reason = "resource", "контроль износа и запаса комплектов"
        elif role == "strategist":
            view, reason = (
                ("rival", "сравнение открытого хронометража")
                if rivals
                else ("points", "расход топлива на серии")
            )
        elif role == "race-engineer" and not prior:
            view, reason = "adaptation", "нет измерений этой машины на конфигурации"
        elif pairs and role in {"aero", "performance", "chief-engineer", "analyst"}:
            view, reason = "development", "есть парное измерение и доступная деталь"
        if (
            role == "strategist"
            and track.get("forecast")
            and track["forecast"]["rain_low_mm_h"] > 1.0
        ):
            view, reason = (
                "adaptation",
                "проверить прогрев на мокром покрытии до короткой серии",
            )
        weight = competence + person.get("ambition", 50) // 5 - person["fatigue"] // 2
        opinions.append(
            dict(
                person=pid,
                role=role,
                priority=view,
                reason=reason,
                weight=weight,
                confidence=competence,
                specialization=person["specialization"],
                fatigue=person["fatigue"],
            )
        )
    for pid, profile in drivers.items():
        opinions.append(
            dict(
                person=pid,
                role="driver",
                priority="adaptation",
                reason="проверить предпочтительный баланс",
                weight=profile["quality"],
            )
        )
    for advisor in duty["consultants"]:
        if advisor["cases"]:
            opinions.append(
                dict(
                    person=advisor["person"],
                    role="technical-advisor",
                    priority="resource",
                    reason="открытый технический запрос",
                    references=advisor["cases"],
                    weight=70,
                )
            )
    totals = {
        key: sum(r["weight"] for r in opinions if r["priority"] == key)
        for key in PRIORITIES
    }
    priority_for_goal = {
        "performance": "pace",
        "economy": "resource",
        "youth": "adaptation",
        "technology": "development",
    }
    target = priority_for_goal.get(mandate, mandate)
    if target in totals and (target != "development" or pairs):
        totals[target] += 80
    priority = max(totals, key=totals.get)
    skills = (
        personnel.evaluate(state["people"][engineer], world, day)["values"]
        if engineer
        else {}
    )
    return dict(
        org=org,
        category=entry["category"],
        engineer=engineer,
        mechanic=staff.get("chief-mechanic"),
        competence=mean(
            [skills.get(k, 0) for k in ("Телеметрия", "Настройка", "Диагностика")]
        ),
        crew=drivers,
        consultants=duty["consultants"],
        prior_feedback=duty["feedback"],
        track=track,
        mandate=mandate,
        rivals=rivals,
        stock=dict(tyres=tyres, mounted=mounted, wear=wear),
        opinions=opinions,
        recommended=priority,
        lab=pairs,
        history=prior,
    )


GOALS = {
    "pace": "qualifying-pace",
    "points": "fuel-consumption",
    "resource": "long-run",
    "development": "component-ab",
    "adaptation": "driver-adaptation",
    "rival": "qualifying-pace",
}


def programme(brief, priority, goal=None):
    goal = goal or GOALS[priority]
    if goal == "component-ab" and not brief["lab"]:
        raise ValueError(
            "Для программы A/B требуются отчёт и допущенная запасная версия."
        )
    tank = CLASSES[brief["category"]].tank_kg
    return dict(
        priority=priority,
        goal=goal,
        laps=max(
            TARGET_LAPS[priority],
            3 if goal in {"tyre-evaluation", "long-run", "fuel-consumption"} else 1,
        ),
        minutes=35 if priority in {"resource", "points", "development"} else 25,
        fuel_kg=round(tank * (0.68 if priority in {"points", "resource"} else 0.38), 3),
        engineer=brief["engineer"],
        mechanic=brief["mechanic"],
        tyre_sets=brief["stock"]["tyres"],
        pair=brief["lab"][0] if goal == "component-ab" else None,
    )


def feedback(brief, driver, sample):
    pilot = brief["crew"][driver]
    # Balance is inferred from the axle temperature spread and steering effort in corners.
    observed = max(
        -1.0, min(1.0, sample["temp_split"] / 24 + sample["steering"] - 0.12)
    )
    preferred = (pilot["preference"] - 50) / 100 + (pilot["response"] - 50) * sample[
        "steering"
    ] / 100
    return dict(
        driver=driver,
        balance=round(preferred - observed, 4),
        quality=pilot["quality"],
        preference=pilot["preference"],
    )


SETUP_DEFAULTS = dict(wing=1.0, bias=0.57, cooling=1.0)
SETUP_LIMITS = dict(wing=(0.88, 1.14), bias=(0.48, 0.68), cooling=(0.78, 1.20))


def hypothesis(brief, setup, report, plan, history=()):
    if not brief["engineer"] or not brief["mechanic"] or not report["feedback"]:
        return None
    driver = report["feedback"]
    competence = brief["competence"] / 100
    compromise = (
        mean(p["preference"] for p in brief["crew"].values()) - driver["preference"]
    ) / 100
    key = f"{brief['engineer']}/{report['session']}/{report['lap']}/{driver['driver']}"
    uncertainty = (sha256(key.encode()).digest()[0] / 127.5 - 1) * (1 - competence)
    balance = (
        driver["balance"] + compromise + uncertainty * (1 - driver["quality"] / 150)
    )
    wing = balance
    if plan["priority"] in {"pace", "rival"}:
        wing -= max(0, report["straight_fraction"] - 0.35)
    # Positive front-wheel locking calls for moving brake effort rearwards.
    signals = {
        "wing": wing,
        "bias": -4 * report.get("brake_lock", 0) - report.get("temp_split", 0) / 55,
    }
    coolant = report.get("coolant")
    if coolant is not None and coolant > 99:
        signals["cooling"] = (coolant - 99) / 15
    elif coolant is not None and coolant < 85 and plan["priority"] == "pace":
        signals["cooling"] = -(85 - coolant) / 55
    # Learn a local direction and step from comparable, completed A/B observations.
    # A novice puts less weight on past evidence. No outcome is added to vehicle pace.
    candidates = []
    for axis, signal in signals.items():
        strength = min(1.0, abs(signal))
        span = {"wing": 0.065, "bias": 0.025, "cooling": 0.085}[axis]
        step = span * (0.25 + 0.75 * strength)
        direction = 1 if signal >= 0 else -1
        current = setup.get(axis, SETUP_DEFAULTS[axis])
        neighbours = [
            trial
            for trial in history
            if trial["axis"] == axis
            and (
                not trial.get("manifest")
                or all(
                    report.get("manifest", {}).get(k) == v
                    for k, v in trial["manifest"].items()
                )
            )
            and trial["driver"] == driver["driver"]
            and trial["compound"] == report.get("compound")
            and trial["verdict"] in {"better", "worse", "unresolved"}
            and trial["to"] != trial["from"]
            and abs(current - trial["from"]) <= 2 * span
        ]
        if neighbours:
            slopes = [
                -trial["delta_s"] * span / (trial["to"] - trial["from"])
                for trial in neighbours
            ]
            slope = median(slopes)
            spread = median(abs(v - slope) for v in slopes)
            weight = (
                competence
                * len(slopes)
                / (len(slopes) + spread / max(0.15, abs(slope)))
            )
            # Small signals and contradictory local measurements justify a smaller step.
            # Convert the measured seconds per search step to units of one timing
            # discrimination interval. A small unresolved change is weak evidence.
            prior = max(-1.0, min(1.0, signal))
            vote = prior * (1 - weight) + max(-3.0, min(3.0, slope / 0.15)) * weight
            direction = 1 if vote >= 0 else -1
            strength = abs(vote)
            failed = [
                t
                for t in neighbours
                if t["verdict"] == "worse"
                and abs(t["from"] - current) < 0.001
                and (t["to"] - current) * direction > 0
            ]
            if failed:
                step = min(
                    step,
                    min(abs(t["to"] - current) for t in failed)
                    * (1 - 0.8 * competence),
                )
                strength *= 1 - 0.8 * competence
        lo, hi = SETUP_LIMITS[axis]
        current = setup.get(axis, SETUP_DEFAULTS[axis])
        value = round(min(hi, max(lo, current + direction * step)), 4)
        if strength > 0.015 and value != current:
            candidates.append((strength, axis, value))
    if not candidates:
        return None
    _, axis, value = max(candidates)
    return dict(setup, **{axis: value})


def compare(a, b):
    """Matched-lap decision. Never attribute a wet, interrupted or dissimilar run to setup."""
    if (
        a["wet"]
        or b["wet"]
        or not a["clean"]
        or not b["clean"]
        or a["driver"] != b["driver"]
        or a["compound"] != b["compound"]
        or abs(a["fuel"] - b["fuel"]) > 12
        or abs(a["asphalt"] - b["asphalt"]) > 8
        or abs(a["traffic"] - b["traffic"]) > 0.18
    ):
        return "inconclusive"
    delta = b["seconds"] - a["seconds"]
    return "worse" if delta > 0.15 else "better" if delta < -0.15 else "unresolved"


def verify_setup(before, after, laps):
    if (
        before["set"] != after["set"]
        or abs(before["surface_c"] - after["surface_c"]) > 12
        or abs(before.get("tyre_wear", 0) - after.get("tyre_wear", 0)) > 0.12
    ):
        return "inconclusive"
    verdict = compare(before, after)
    if verdict not in {"better", "worse"}:
        return verdict
    baseline = [
        lap["seconds"]
        for lap in laps
        if lap["at"] <= before["at"]
        and lap["setup"] == before["setup"]
        and lap["set"] == before["set"]
        and compare(lap, before) != "inconclusive"
    ]
    if len(baseline) > 1:
        centre = median(baseline)
        noise = max(0.15, median(abs(v - centre) for v in baseline))
        difference = after["seconds"] - centre
        if abs(difference) <= noise or (difference < 0) != (verdict == "better"):
            return "unresolved"
    return verdict


def correlate(pair, a, b):
    result = dict(
        report=pair["report"],
        method=pair["method"],
        metric=pair["metric"],
        predicted=pair["predicted"],
        uncertainty=pair["uncertainty"],
        a=a["session"],
        b=b["session"],
        status="inconclusive",
    )
    metric = {"lift_area_m2": "lift_area", "power_kw": "power"}.get(pair["metric"])
    if (
        not metric
        or compare(a, b) == "inconclusive"
        or a["setup"] != b["setup"]
        or a["manifest"].get(pair["axis"]) != pair["a"]
        or b["manifest"].get(pair["axis"]) != pair["b"]
        or not a[metric]
        or not b[metric]
    ):
        return result
    if any(
        a["manifest"].get(k) != serial
        for k, serial in b["manifest"].items()
        if k not in {pair["axis"], "tyre"}
    ):
        return result
    a_bands, b_bands = a["bands"][metric], b["bands"][metric]
    common = sorted(a_bands.keys() & b_bands.keys())
    if not common:
        return result
    differences = [b_bands[k] - a_bands[k] for k in common]
    delta = mean(differences)
    uncertainty = sqrt(
        pstdev(differences) ** 2
        + pair["uncertainty"] ** 2
        + (0.025 * (abs(b[metric]) + abs(a[metric]))) ** 2
    )
    return dict(
        result,
        observed=delta,
        residual=delta - pair["predicted"],
        uncertainty=uncertainty,
        status="consistent"
        if abs(delta - pair["predicted"]) <= uncertainty
        else "discrepant",
    )


def matched_test(pair, baseline, candidate):
    # Prefer admissible samples with similar fuel loads. Selection is independent
    # of whether the result agrees with the laboratory or improves lap time.
    return min(
        ((a, b, correlate(pair, a, b)) for a in baseline for b in candidate),
        key=lambda match: (
            "observed" not in match[2],
            not (match[0]["clean"] and match[1]["clean"]),
            abs(match[0]["fuel"] - match[1]["fuel"]),
            match[0]["lap"],
            match[1]["lap"],
        ),
    )

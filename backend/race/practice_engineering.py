"""The engineers' notebook. Inputs are signed observations, staff profiles and public timing."""

from math import sqrt
from statistics import mean, pstdev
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


def hypothesis(brief, setup, report, plan):
    author = brief["engineer"]
    if not author or not brief["mechanic"] or not report["feedback"]:
        return None
    driver = report["feedback"]
    # Other crew members express a preference, not a measurement from a lap they did not drive.
    preferences = brief["crew"].values()
    compromise = (
        mean(p["preference"] for p in preferences) - driver["preference"]
    ) / 100
    key = f"{author}/{report['session']}/{report['lap']}/{driver['driver']}"
    error = (sha256(key.encode()).digest()[0] / 127.5 - 1) * (
        1 - brief["competence"] / 100
    )
    diagnosis = driver["balance"] + compromise + error * (1 - driver["quality"] / 150)
    change = 0.04 if diagnosis >= 0 else -0.04
    if plan["priority"] in {"pace", "rival"} and report["straight_fraction"] > 0.4:
        change = -0.04
    new = max(0.88, min(1.14, setup["wing"] + change))
    if abs(new - setup["wing"]) < 0.001:
        return dict(
            setup, bias=round(max(0.48, min(0.68, setup["bias"] + change / 4)), 4)
        )
    return dict(setup, wing=round(new, 4))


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

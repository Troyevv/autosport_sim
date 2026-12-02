"""Freeze the sporting permissions, named equipment and workforce for the native box."""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
from .. import components
from ..catalog import lineup_for

from .vehicles import CLASSES, COMPOUNDS, CORNERS, pit_staff, staff_condition
from ..components.catalog import SEASON_PARTS

SLOTS = (
    "chassis",
    "cooling",
    "engine",
    "brakes",
    "rear-wing",
    "floor",
    "suspension",
    "transmission",
    "tyre",
)
QUANTITIES = ("distance_m", "temperature_c", "wear", "damage", "failed")


@dataclass(frozen=True)
class PitRequest:
    box: bool = True
    tyres: str = ""
    repair: bool = False
    fuel: float = 0.0
    driver: str = ""
    wing: float = 0.0
    bias: float = 0.0
    garage: bool = False
    cooling: float = 0.0


@dataclass(frozen=True)
class PitRules:
    speed_kmh: int
    wheel_time: float
    fuel_rate: float = 0.0
    handover: float = 0.0
    serial_fuel: bool = False
    race_service: bool = True


# The wheel work and fuelling rates are engineering estimates, in seconds and kg/s.
RULES = {
    "f1": PitRules(80, 2.2),
    "f2": PitRules(60, 4),
    "f3": PitRules(60, 4),
    "dtm": PitRules(50, 7),
    "wec": PitRules(60, 12, 1.65, 18, True),
    "freca": PitRules(60, 7),
    **{f"f4-{country}": PitRules(60, 8) for country in ("it", "gb", "es")},
    "kart-ok": PitRules(20, 35, race_service=False),
    "kart-okj": PitRules(20, 35, race_service=False),
}


def part_state(condition, ambient):
    return dict(
        distance=condition.get("distance_m", 0),
        wear=condition.get("wear_ppm", 0) / 1e6,
        damage=float(condition.get("damaged", False)),
        failed=condition.get("damaged", False),
        temperature=ambient,
        hazard_left=0.0,
        diagnosed=False,
    )


def configure(field, layout, kind, ambient, brought_parts, brought_sets):
    boxes = layout.boxes()

    # WEC has one garage per entry. Sprint single-seater teams share their box.
    def bay_key(row):
        return (
            row["entry"] if row["series"] == "wec" else row.get("entrant", row["org"])
        )

    keys = sorted({bay_key(row) for row in field})
    # Some layouts have fewer marked bays than visiting teams. Share existing
    # positions; the same physical capacity check applies to all occupants.
    bays = {
        key: boxes[min(len(boxes) - 1, int((i + 0.5) * len(boxes) / len(keys)))]
        for i, key in enumerate(keys)
    }
    for row in field:
        if "service" in row and not brought_parts and not brought_sets:
            continue
        rules = RULES[row["series"]]
        limit = rules.speed_kmh
        if row["series"] == "f1" and layout.info["id"].split(":")[0] in {
            "circuit-de-monaco",
            "albert-park",
        }:
            limit = 60
        if row["series"] == "dtm" and layout.info["id"] == "norisring:gp":
            limit = 40
        previous_parts = row.get("prior_parts", {}) | brought_parts
        previous_sets = row.get("prior_sets", {}) | brought_sets
        fitted = {}
        for slot, manifest in row["components"].items():
            life = row.get("life_m", {}).get(slot)
            if life is None:
                # The earlier admission format froze the drawing ID without its life.
                drawing = SEASON_PARTS.specs.get(manifest["specification"])
                if drawing is None:
                    # An older team's custom drawing still names its installed base family.
                    base = SEASON_PARTS.installed.get(row["entry"], {}).get(slot)
                    drawing = (
                        SEASON_PARTS.specs[SEASON_PARTS.stock[base]["spec"]]
                        if base
                        else None
                    )
                if drawing is None:
                    raise ValueError(
                        f"Missing component life for {manifest['instance']}"
                    )
                life = drawing["life_m"]
            serial = manifest["instance"]
            initial = part_state(row.get("condition", {}).get(slot, {}), ambient)
            if serial in previous_parts:
                previous = previous_parts[serial]
                if previous["specification"] != manifest["specification"]:
                    raise ValueError("Component condition drawing mismatch")
                initial = deepcopy(previous["state"])
            fitted[slot] = dict(
                serial=serial,
                life=life,
                initial=initial,
                defect=row.get("faults", {}).get(serial, 0),
            )
        mounted = row["tyre_set"]
        sets = []
        for serial, spare in [
            (mounted, dict(compound=row["compound"])),
            *sorted(row.get("spares", {}).items()),
        ]:
            name = spare["compound"]
            grip, wear, drain, shift, tread = COMPOUNDS[name]
            initial = (
                fitted["tyre"]["initial"]
                if serial == mounted
                else part_state(spare["condition"], ambient)
            )
            wheels = deepcopy(row["start"]["tyres"])
            if serial != mounted:
                for t in wheels:
                    t.update(
                        surface=ambient,
                        core=ambient,
                        wear=initial["wear"],
                        degradation=0.0,
                        grain=0.0,
                        blister=0.0,
                        flat=0.0,
                        cycles=0,
                        hot=False,
                        punctured=False,
                    )
            saved = previous_sets.get(serial)
            if saved:
                if (saved["specification"], saved["compound"], saved["wheel_ids"]) != (
                    row["components"]["tyre"]["specification"],
                    name,
                    [f"{serial}/{c}" for c in ("fl", "fr", "rl", "rr")],
                ):
                    raise ValueError("Tyre stock identity mismatch")
                wheels = deepcopy(saved["tyres"])
            if serial in previous_parts:
                if (
                    previous_parts[serial]["specification"]
                    != row["components"]["tyre"]["specification"]
                ):
                    raise ValueError("Tyre component drawing mismatch")
                initial = deepcopy(previous_parts[serial]["state"])
                if not saved:
                    # Only aggregate wear is available without a four-wheel trace.
                    # Preserve the observed maximum instead of resetting it on tick one.
                    observed = max(w["wear"] for w in wheels)
                    for wheel in wheels:
                        wheel["wear"] = min(
                            1.0, max(0.0, wheel["wear"] + initial["wear"] - observed)
                        )
                    thermal_delta = initial["temperature"] - sum(
                        w["core"] for w in wheels
                    ) / len(wheels)
                    for wheel in wheels:
                        wheel["core"] += thermal_delta
                        wheel["surface"] += thermal_delta
                    if initial["failed"] and not any(w["punctured"] for w in wheels):
                        max(wheels, key=lambda w: w["wear"])["punctured"] = True
            initial["wear"] = max(w["wear"] for w in wheels)
            initial["temperature"] = sum(w["core"] for w in wheels) / len(wheels)
            sets.append(
                dict(
                    serial=serial,
                    defect=row.get("faults", {}).get(serial, 0),
                    compound=name,
                    grip=grip,
                    wear=wear,
                    drain=drain,
                    shift=shift - COMPOUNDS[row["compound"]][3],
                    tread=tread,
                    initial=initial,
                    tyres=wheels,
                )
            )
        crew = [row["driver"], *row.get("crew", [])[1:]] if "driver" in row else []
        bay, offset = bays[bay_key(row)]
        row["start"]["tyres"] = deepcopy(sets[0]["tyres"])
        row["service"] = dict(
            team=bay_key(row),
            bay=bay,
            offset=offset,
            limit=limit / 3.6,
            wheel_time=rules.wheel_time,
            tank=CLASSES[row["category"]].tank_kg,
            fuel_rate=rules.fuel_rate,
            garage_access=kind in {"practice", "test", "qualifying"},
            setup_work=kind in {"practice", "test"} and not row.get("parc_ferme"),
            handover=rules.handover,
            serial_fuel=rules.serial_fuel,
            allowed=rules.race_service or kind not in {"race", "sprint"},
            drivers=crew,
            sets=sets,
            fitted=fitted,
            **row.get("mechanics", pit_staff({})),
        )


def inventory(field, states):
    parts, tyres = {}, {}
    for entry in field:
        s = states[entry["entry"]]
        for slot, manifest in entry["components"].items():
            if slot != "tyre":
                parts[manifest["instance"]] = dict(
                    specification=manifest["specification"], state=s["parts"][slot]
                )
        used = {int(i): item for i, item in s["removed"].items()}
        used[s["stop"]["mounted"]] = dict(tyres=s["tyres"], part=s["parts"]["tyre"])
        drawing = entry["components"]["tyre"]["specification"]
        for i, item in used.items():
            set_spec = entry["service"]["sets"][i]
            serial = set_spec["serial"]
            parts[serial] = dict(specification=drawing, state=item["part"])
            tyres[serial] = dict(
                specification=drawing,
                compound=set_spec["compound"],
                wheel_ids=[f"{serial}/{c}" for c in CORNERS],
                tyres=item["tyres"],
            )
    return parts, tyres


def commit_inventory(career, session_id, field, checkpoint):
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= 220:
        raise ValueError("Invalid service session identity")
    data = career["components"]
    states = checkpoint["states"]
    parts, tyres = inventory(field, states)
    crew_by_team = {}
    starting_fatigue = {}
    for row in field:
        if row.get("staff_basis"):
            team = row["service"]["team"]
            starting_fatigue[team] = max(
                starting_fatigue.get(team, 0.0), row["service"]["fatigue"]
            )
            observed = states[row["entry"]]["stop"]["crew_fatigue"]
            crew_by_team[team] = max(crew_by_team.get(team, 0.0), observed)
    digest = sha256(
        json.dumps(
            [
                checkpoint["tick"],
                parts,
                tyres,
                {k: v["stop"]["mounted"] for k, v in states.items()},
                *([crew_by_team] if crew_by_team else []),
            ],
            sort_keys=True,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    prior = data.get("race_receipts", {}).get(session_id)
    if prior is not None:
        if prior != digest:
            raise ValueError("Conflicting service receipt")
        return
    updates = {}
    staff_changes = {}
    mounted_updates = {}
    usage = {}
    world = lineup_for(career)
    occupied = {
        iid
        for eid in world["entries"]
        for iid in components.mounting(career, eid).values()
    }
    for entry in field:
        eid = entry["entry"]
        if "stock_basis" not in entry or career["date"] != entry["day"]:
            raise ValueError("Dated career admission required for stock changes")
        for key, basis in entry.get("staff_basis", {}).items():
            if staff_condition(career, basis["table"], key) != basis:
                raise ValueError("Pit crew changed during session")
            team = entry["service"]["team"]
            # Count a shared sprint crew once. A WEC workforce can staff several
            # distinct garages; its fatigue is the mean change of those crews.
            change = crew_by_team[team] - starting_fatigue[team]
            staff_changes.setdefault(key, (basis, {}))[1][team] = change
        installed = {slot: p["instance"] for slot, p in entry["components"].items()}
        if components.mounting(career, eid) != installed:
            raise ValueError("Fitted assembly changed during session")
        s = states[eid]
        sets = entry["service"]["sets"]
        mounted_updates[eid] = sets[s["stop"]["mounted"]]["serial"]
        used = {
            *installed.values(),
            mounted_updates[eid],
            *(sets[int(i)]["serial"] for i in s["removed"]),
        }
        extras = used - set(installed.values())
        if extras and not extras.issubset(
            components.stockroom(career, world, world["entries"][eid])
        ):
            raise ValueError("Conflicting component or tyre stock movement")
        for iid in used:
            old = components.condition(career, iid)
            basis = entry["stock_basis"][iid]
            last = data.get("race_stock", {}).get(iid, {}).get("session")
            if (
                old != basis["summary"]
                or last != basis["session"]
                or (iid not in installed.values() and iid in occupied)
            ):
                raise ValueError("Conflicting component or tyre stock movement")
            prior_part = entry.get("prior_parts", {}).get(iid)
            if (
                prior_part
                and components.race_condition(career, iid)["part"] != prior_part
            ):
                raise ValueError("Component condition changed during session")
            measured = parts[iid]["state"]
            summary = dict(
                distance_m=round(measured["distance"]),
                wear_ppm=round(1e6 * measured["wear"]),
                damaged=measured["failed"],
            )
            updates[iid] = dict(
                summary=summary,
                session=session_id,
                part=parts[iid],
                tyres=tyres.get(iid),
            )
            key = "race/" + sha256(json.dumps([session_id, iid]).encode()).hexdigest()
            usage[key] = dict(
                reference=key,
                entry=eid,
                instance=iid,
                distance_m=summary["distance_m"] - old["distance_m"],
                wear_ppm=max(0, summary["wear_ppm"] - old["wear_ppm"]),
                damaged=summary["damaged"],
                date=career["date"],
                revision=career["revision"] + 1,
            )
    # All preconditions are checked before changing the first serial. Career
    # storage commits the resulting checkpoint with the caller's other effects.
    for key, (basis, teams) in staff_changes.items():
        exact = max(0.0, min(1.0, basis["exact"] + sum(teams.values()) / len(teams)))
        percent = round(100 * exact)
        career[basis["table"]][key]["fatigue"] = percent
        data.setdefault("race_staff", {})[key] = dict(
            day=career["date"], percent=percent, exact=exact, session=session_id
        )
    for eid, iid in mounted_updates.items():
        data["mounts"].setdefault(eid, {})["tyre"] = iid
    data["condition"].update({iid: item["summary"] for iid, item in updates.items()})
    data["usage"].update(usage)
    data.setdefault("race_stock", {}).update(updates)
    data.setdefault("race_receipts", {})[session_id] = digest

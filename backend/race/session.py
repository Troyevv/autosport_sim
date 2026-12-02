"""Private, fixed-step race physics boundary. No database or Python callbacks per tick."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from threading import Lock
from itertools import groupby
from hashlib import sha256

from _race_space import Dynamics

from .service import (
    PitRequest,
    SLOTS,
    QUANTITIES,
    configure,
    inventory,
    commit_inventory,
)
from .layouts import VERSION, event_layout, load_layout
from .vehicles import CORNERS, career_vehicle
from ..catalog import lineup_for
from ..statistics.models import ChannelBlock, Fact, Component, Context as FactContext

TICK_US = 20_000
BASE_CHANNELS = (
    "tick",
    "s_m",
    "d_m",
    "x_m",
    "y_m",
    "z_m",
    "heading_rad",
    "distance_m",
    "lap",
    "speed_m_s",
    "ax_m_s2",
    "ay_m_s2",
    "fuel_kg",
    "energy_kj",
    "coolant_c",
    "gear",
    "rpm",
    "combustion_kw",
    "electric_kw",
    "throttle",
    "brake",
    "steer_rad",
    "drs",
    "drag_n",
    "downforce_n",
    "front_aero",
    "airflow",
    "wake",
    "contact",
    "shift",
)
WHEEL_CHANNELS = (
    "surface_c",
    "core_c",
    "pressure_kpa",
    "wear",
    "degradation",
    "grain",
    "blister",
    "flat",
    "cycles",
    "punctured",
    "load_n",
    "mu",
    "fx_n",
    "fy_n",
    "lock",
    "slip_w",
)
CHANNELS = (
    BASE_CHANNELS
    + tuple(f"{wheel}_{name}" for wheel in CORNERS for name in WHEEL_CHANNELS)
    + (
        "profile_m_s",
        "profile_curvature_m_inv",
        "profile_offset_m",
        "wheelspin",
        "clutch",
        "push_force_n",
        "pit_road",
        "pit_phase",
        "driver_index",
        "set_index",
        "retired",
    )
    + tuple(f"part/{slot}/{quantity}" for slot in SLOTS for quantity in QUANTITIES)
)
INDEX = {name: i for i, name in enumerate(CHANNELS)}


@dataclass(frozen=True)
class Command:
    automatic: bool = True
    throttle: float = 0.0
    brake: float = 0.0
    steer: float = 0.0
    deploy: float = 1.0
    preference: float = 0.0
    drs: bool = True
    gear: int = 0
    flag: int = 0
    clutch: float = 1.0
    push: bool = False
    reverse: bool = False
    ignition: bool = True
    service: PitRequest = PitRequest(box=False)
    load_limit: float = 1.0


def archive_component(part):
    # #35 uses the design family as specification and the immutable drawing ID as version.
    return dict(
        part,
        component=part["product"],
        specification=part["component"],
        version=part["specification"],
    )


class Session:
    """All identities, setups and installed versions are frozen before the first tick."""

    def __init__(
        self,
        layout_id,
        field,
        *,
        seed=0,
        ambient=22.0,
        track_c=30.0,
        water_mm=0.0,
        drs_enabled=True,
        kind="test",
        layout_version=VERSION,
        tyre_sets=None,
        component_states=None,
        formation=False,
    ):
        if kind not in {"test", "practice", "qualifying", "sprint", "race"}:
            raise ValueError("Unknown session kind")
        if formation and kind not in {"race", "sprint"}:
            raise ValueError("Formation requires a race start")
        layout = load_layout(layout_id, layout_version)
        field = deepcopy(field)
        envelopes = [
            tuple(row["spec"][k] for k in ("length", "width", "height"))
            for row in field
        ]
        grid = layout.grid(len(field), envelopes)
        for row, (s, d) in zip(field, grid, strict=True):
            saved = (tyre_sets or {}).get(row["tyre_set"])
            if saved is not None:
                if (saved["specification"], saved["compound"], saved["wheel_ids"]) != (
                    row["components"]["tyre"]["specification"],
                    row["compound"],
                    row["wheel_ids"],
                ):
                    raise ValueError("Mounted set identity or compound mismatch")
                row["start"]["tyres"] = deepcopy(saved["tyres"])
            row["start"].setdefault("s", s)
            row["start"].setdefault("d", d)
        configure(field, layout, kind, ambient, component_states or {}, tyre_sets or {})
        people = [p["id"] for row in field for p in row["service"]["drivers"]]
        if len(people) != len(set(people)):
            raise ValueError("Driver admitted to two entries")
        serials = [
            part["instance"] for row in field for part in row["components"].values()
        ]
        if len(serials) != len(set(serials)):
            raise ValueError("Physical serial belongs to two entries")
        self._lock = Lock()
        self._config = dict(
            layout_id=layout_id,
            layout_version=layout_version,
            field=field,
            seed=seed,
            ambient=ambient,
            track_c=track_c,
            water_mm=water_mm,
            drs_enabled=drs_enabled,
            kind=kind,
            formation=formation,
        )
        conditions = dict(
            seed=seed,
            race_start=kind in {"race", "sprint"},
            formation=formation,
            ambient=ambient,
            track_c=track_c,
            water_mm=water_mm,
            drs_enabled=drs_enabled,
            unrestricted_drs=kind not in {"race", "sprint"},
            zones=layout.info["drs"],
            sectors=layout.info["sectors"],
            pit_apron=[
                layout.info["boxes"]["start_fraction"],
                layout.info["boxes"]["end_fraction"],
            ],
            # Estimated confined tunnel section of the 2025 Monaco layout.
            barrier_zones=[(0.48, 0.54)] if layout_id == "circuit-de-monaco:gp" else [],
        )
        self._native = Dynamics(layout.track, conditions, field)

    @classmethod
    def for_event(cls, state, event_id, entries, *, options=None, **conditions):
        """Resolve the calendar layout and admit dated career serials in grid order."""
        world = lineup_for(state)
        event = next((e for e in world["events"] if e["id"] == event_id), None)
        if (
            not event
            or not event_layout(event)
            or not event["start"] <= state["date"] <= event["end"]
        ):
            raise ValueError("No circuit session on the career date for this event")
        field = []
        for entry in entries:
            if world["entries"][entry]["championship"] != event["series"]:
                raise ValueError("Entry is outside event series")
            field.append(
                career_vehicle(
                    state,
                    entry,
                    wet=conditions.get("water_mm", 0) > 0,
                    **(options or {}).get(entry, {}),
                )
            )
        conditions.setdefault("seed", state["setup"]["seed"])
        return cls(event_layout(event), field, **conditions)

    def _inventory(self):
        with self._lock:
            return inventory(self._config["field"], self._native.checkpoint()["states"])

    def tyre_sets(self):
        """Rubber and thermal history of mounted and removed sets."""
        return self._inventory()[1]

    def component_states(self):
        """Lifetime counters and surviving condition, keyed by physical serial."""
        return self._inventory()[0]

    def apply_service(self, career, session_id):
        """Apply verified stock movements inside the caller's career transaction."""
        with self._lock:
            commit_inventory(
                career, session_id, self._config["field"], self._native.checkpoint()
            )

    def schedule(self, orders):
        """Each (absolute tick, entry, command) takes effect before integration."""
        with self._lock:
            self._native.enqueue(
                [
                    dict(tick=tick, entry=entry, command=asdict(cmd))
                    for tick, entry, cmd in orders
                ]
            )

    def advance(self, ticks, *, sample_every=5):
        with self._lock:
            batch = self._native.advance(ticks, sample_every)
            batch["period_ticks"] = sample_every
            return batch

    def checkpoint(self):
        with self._lock:
            return dict(
                version=1,
                physics_revision=5,
                config=deepcopy(self._config),
                native=self._native.checkpoint(),
            )

    @classmethod
    def resume(cls, saved):
        if saved["version"] != 1 or saved.get("physics_revision", 1) not in {
            1,
            2,
            3,
            4,
            5,
        }:
            raise ValueError("Unsupported race physics checkpoint")
        result = cls(**saved["config"])
        result._native.restore(saved["native"])
        return result

    def _driver_context(self, vehicle, context, driver_index=0):
        if "day" not in vehicle:
            raise ValueError("Statistics require a dated career admission")
        if (
            context.car,
            context.entry,
            context.org,
            context.series,
            context.regulation,
            context.layout,
            context.layout_version,
            context.session_kind,
        ) != (
            vehicle["car"],
            vehicle["entry"],
            vehicle["org"],
            vehicle["series"],
            vehicle["configuration"]["regulation"],
            self._config["layout_id"],
            self._config["layout_version"],
            self._config["kind"],
        ):
            raise ValueError("Telemetry context differs from frozen admission")

        crew = vehicle["service"]["drivers"]
        driver = crew[driver_index]["id"] if crew else None
        if (
            context.person is not None
            and driver
            and context.person not in (crew[0]["id"], driver)
        ):
            raise ValueError("Statistics driver differs from frozen admission")
        return context.model_copy(update={"person": driver or context.person})

    def component_facts(self, contexts):
        """Compact odometer observations survive expiry or disabling of sampled telemetry."""
        with self._lock:
            saved = self._native.checkpoint()
        at_us = saved["tick"] * TICK_US
        for v in self._config["field"]:
            s = saved["states"][v["entry"]]
            ctx = self._driver_context(v, contexts[v["entry"]], s["stop"]["driver"])
            parts = [
                (slot, state, s["stop"]["mounted"])
                for slot, state in s["parts"].items()
                if slot in v["components"]
            ]
            parts.extend(
                ("tyre", item["part"], int(i)) for i, item in s["removed"].items()
            )
            for slot, part, idx in parts:
                manifest = archive_component(v["components"][slot])
                if slot == "tyre":
                    manifest["instance"] = v["service"]["sets"][idx]["serial"]
                identity = (ctx.session, ctx.entry, manifest["instance"], at_us)
                yield Fact(
                    version=1,
                    day=v["day"],
                    access="technical",
                    data=dict(
                        kind="technical-event",
                        context=dict(
                            ctx.model_dump(),
                            component=manifest,
                            contract=v["contracts"].get(slot),
                        ),
                        code="odometer",
                        source_id="odometer/"
                        + sha256(repr(identity).encode()).hexdigest(),
                        at_us=at_us,
                        measurements=[
                            dict(quantity="distance", unit="m", value=part["distance"]),
                            dict(quantity="wear", unit="1", value=part["wear"]),
                        ],
                    ),
                )

    def event_facts(self, batch, contexts):
        """Archive measured race facts and private decisions on the shared #35 contract."""
        entries = {v["entry"]: v for v in self._config["field"]}
        for event in batch["events"]:
            entry = event["entry"]
            vehicle = entries[entry]
            context = contexts[entry]
            context = self._driver_context(vehicle, context, event["driver_index"])
            slot = event["slot"]
            if slot:
                part = vehicle["components"][slot]
                if slot == "tyre":
                    part = dict(
                        part,
                        instance=vehicle["service"]["sets"][event["set_index"]][
                            "serial"
                        ],
                    )
                context = context.model_copy(
                    update={
                        "component": Component(**archive_component(part)),
                        "contract": vehicle["contracts"].get(slot),
                    }
                )
            end_us = round(event["time_s"] * 1e6)
            if event["kind"] == "lap":
                start = round((event["time_s"] - event["elapsed_s"]) * 1e6)
                gates = [
                    start,
                    *[round(t * 1e6) for t in event["split_times_s"]],
                    end_us,
                ]
                data = dict(
                    kind="lap",
                    lap=event["lap"],
                    elapsed_us=end_us - start,
                    sectors_us=[b - a for a, b in zip(gates, gates[1:])],
                    eligible_for_record=False,
                )
            else:
                code = event["kind"]
                internal = code in {
                    "attack",
                    "counterattack",
                    "attack-aborted",
                    "crossover",
                    "defence",
                    "steering-error",
                    "missed-braking",
                    "pit-request",
                    "pit-request-rejected",
                }
                kind = (
                    "strategy"
                    if internal
                    else "position"
                    if code in {"position", "attack-completed"}
                    else "incident"
                )
                if slot:
                    kind = "technical-event"
                elif code == "driver-change":
                    kind = "stint"
                elif not internal and (
                    code.startswith("pit-") or code == "unsafe-release-held"
                ):
                    kind = "pit-stop"
                source = f"{entry}/{event['other']}/{end_us}"
                if (
                    slot
                    or code.startswith("pit-")
                    or kind in {"pit-stop", "stint"}
                    or code == "retirement"
                ):
                    identity = (
                        context.session,
                        entry,
                        code,
                        slot,
                        event["other"],
                        end_us,
                        event.get("sequence", 0),
                    )
                    source = sha256(repr(identity).encode()).hexdigest()
                measures = event["measurements"]
                if code == "pit-exit" and event["cause"] == "profile-reference":
                    value = measures["pit_loss_s"]
                    yield Fact(
                        version=1,
                        day=vehicle["day"],
                        access="estimate",
                        data=dict(
                            kind="estimate",
                            source_id="pit-loss/" + source,
                            context=context.model_dump(
                                include=set(FactContext.model_fields)
                            ),
                            quantity="pit_loss",
                            unit="s",
                            low=value,
                            high=value,
                        ),
                    )
                    measures = {
                        k: v
                        for k, v in measures.items()
                        if k not in {"pit_loss_s", "reference_s"}
                    }
                data = dict(
                    kind=kind,
                    source_id=source if code == "contact" else f"{code}/{source}",
                    at_us=end_us,
                    related_event=None,
                    code="vehicle-contact"
                    if code == "contact"
                    else f"{code}/{event['cause']}"
                    if event["cause"] and code != "pit-exit"
                    else code,
                    measurements=(
                        [
                            dict(
                                quantity="position",
                                unit="place",
                                value=event["position"],
                            )
                        ]
                        if "position" in event
                        else [
                            dict(quantity=k, unit=channel_identity(k)[2], value=v)
                            for k, v in measures.items()
                        ]
                    ),
                )
            yield Fact(
                version=1,
                day=vehicle["day"],
                access={"strategy": "internal", "technical-event": "technical"}.get(
                    data["kind"], "public"
                ),
                data=dict(data, context=context),
            )

    def channel_blocks(self, batch, contexts, *, period_ticks):
        """Emit #35 blocks with frozen component ownership and dated supply rights."""
        if period_ticks < 1 or period_ticks != batch["period_ticks"]:
            raise ValueError("Positive recording period required")
        entries = {c["entry"]: c for c in self._config["field"]}
        for entry, rows in batch["rows"].items():
            vehicle = entries[entry]
            context = contexts[entry]
            if any(b[0] - a[0] != period_ticks for a, b in zip(rows, rows[1:])):
                raise ValueError("Samples have a different recording period")

            def identities(r):
                return int(r[INDEX["driver_index"]]), int(r[INDEX["set_index"]])

            for (driver_idx, set_idx), group in groupby(rows, identities):
                ctx = self._driver_context(vehicle, context, driver_idx)
                yield from self._blocks(
                    vehicle, ctx, list(group), set_idx, period_ticks
                )

    @staticmethod
    def _blocks(vehicle, context, rows, set_idx, period_ticks):
        for index, col in enumerate(CHANNELS[1:], 1):
            slot, name, unit = channel_identity(col)
            if slot == "transmission" and vehicle["spec"]["kart"]:
                continue
            if col in {"energy_kj", "electric_kw"} and not vehicle["spec"]["motor_kw"]:
                continue
            if col == "drs" and not vehicle["spec"]["drs"]:
                continue
            ctx = context.model_dump()
            part = vehicle["components"].get(slot)
            if col.startswith("part/") and not part:
                continue
            if slot == "tyre":
                serial = vehicle["service"]["sets"][set_idx]["serial"]
                part = dict(part, instance=serial)
            if slot == "tyre" and not col.startswith("part/"):
                wheel, quantity = col.split("_", 1)
                part = dict(part, instance=f"{serial}/{wheel}")
                name = {"surface_c": "temperature"}.get(quantity, quantity)
            ctx.update(
                component=archive_component(part) if part else None,
                contract=vehicle["contracts"].get(slot),
            )
            for i in range(0, len(rows), 4096):
                chunk = rows[i : i + 4096]
                yield ChannelBlock(
                    version=1,
                    day=vehicle["day"],
                    context=ctx,
                    channel=name,
                    unit=unit,
                    first_us=int(chunk[0][0]) * TICK_US,
                    period_us=period_ticks * TICK_US,
                    values=[row[index] for row in chunk],
                )


def channel_identity(col):
    if col.startswith("part/"):
        _, slot, quantity = col.split("/")
        return (
            slot,
            "component_" + quantity,
            {"distance_m": "m", "temperature_c": "degC"}.get(quantity, "1"),
        )
    if col == "coolant_c":
        return "engine", "temperature", "degC"
    if col == "combustion_kw":
        return "engine", "power", "kW"
    if col == "gear":
        return "transmission", "mode", "gear"
    if col in {"rpm", "fuel_kg", "energy_kj", "electric_kw"}:
        slot = "engine"
    elif col in {"gear", "shift"}:
        slot = "transmission"
    elif col.split("_", 1)[0] in CORNERS:
        slot = "tyre"
    else:
        slot = None
    units = {
        "m": "m",
        "m_s": "m/s",
        "m_inv": "1/m",
        "m_s2": "m/s²",
        "rad": "rad",
        "kg": "kg",
        "kj": "kJ",
        "kw": "kW",
        "n": "N",
        "kpa": "kPa",
        "w": "W",
        "c": "degC",
        "rpm": "rpm",
        "s": "s",
    }
    unit = next(
        (
            value
            for suffix, value in units.items()
            if col == suffix or col.endswith("_" + suffix)
        ),
        "1",
    )
    return slot, col, unit

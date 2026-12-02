"""Private, fixed-step race physics boundary. No database or Python callbacks per tick."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import date
from math import ceil, isfinite
from threading import Lock
from itertools import groupby
from hashlib import sha256

from _race_space import Dynamics, Road

from .direction import bulletin, weather_for
from .service import (
    PitRequest,
    SLOTS,
    QUANTITIES,
    configure,
    inventory,
    commit_inventory,
)
from .layouts import VERSION, event_layout, load_layout
from .vehicles import CORNERS, career_vehicle, compounds
from .. import components
from ..catalog import lineup_for
from ..statistics.models import (
    ChannelBlock,
    Fact,
    Component,
    Context as FactContext,
    SessionScope,
)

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
    + (
        "water_mm",
        "surface_rubber",
        "asphalt_c",
        "air_c",
        "rain_mm_h",
        "vsc_delta_s",
        "marshal_flag",
    )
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
        weather=None,
        distance_laps=None,
        duration_s=None,
        sporting_rules=None,
        weekend_id=None,
        session_id=None,
        weekend_start_s=None,
        pit_release=False,
        release_delays=None,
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
        if pit_release:
            if release_delays:
                field.sort(key=lambda car: release_delays.get(car["entry"], 0))
            road = layout.track.ribbon(Road.pit)
            spacing = max(length for length, _, _ in envelopes) + 1.8
            pole = road.length - 2 * spacing
            if pole - len(field) * spacing <= 0:
                raise ValueError("Field exceeds pit exit staging capacity")
            grid = [(pole - i * spacing, 0.0) for i in range(len(field))]
            release_tick = 0
            for row in field:
                ready = ceil(50 * (release_delays or {}).get(row["entry"], 0))
                release_tick = max(ready, release_tick)
                row["start"].update(v=0.0, pit_release_tick=release_tick)
                # Staged cars share an exit lane. Leave room for the preceding out-lap.
                release_tick += 450
        else:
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
        if not field:
            raise ValueError("Empty session field")
        if kind != "test" and len({row["series"] for row in field}) != 1:
            raise ValueError("Competition requires one championship bulletin")
        weekend_id = weekend_id or layout_id
        session_id = session_id or kind
        if weekend_start_s is None:
            weekend_start_s = {
                "test": 0,
                "practice": 36000,
                "qualifying": 50400,
                "sprint": 45000,
                "race": 54000,
            }[kind]
        if (
            not isfinite(weekend_start_s)
            or not 0 <= weekend_start_s <= 7 * 86400
            or weekend_start_s != int(weekend_start_s)
        ):
            raise ValueError("Invalid weekend session time")
        weather = deepcopy(
            weather_for(
                seed,
                "practice" if pit_release and kind == "test" else kind,
                weather,
                weekend_id,
                weekend_start_s,
                layout.track.ribbon(Road.circuit).length,
            )
        )
        rules = deepcopy(
            sporting_rules
            or bulletin(field[0]["series"], kind, layout, distance_laps, duration_s)
        )
        if pit_release:
            rules.update(sc=False, vsc=False)
            if kind == "qualifying":
                # Race control restores the remaining qualifying window on a red restart.
                rules["suspend_clock"] = True
            for car in field:
                car["service"]["timed_qualifying"] = kind == "qualifying"
                if "fitting_window" in car:
                    start, end = car["fitting_window"]
                    car["service"].update(
                        fitting_start=50 * start, fitting_end=50 * end
                    )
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
            weekend_id=weekend_id,
            session_id=session_id,
            weekend_start_s=weekend_start_s,
            formation=formation,
            pit_release=pit_release,
            release_delays=release_delays,
            weather=weather,
            sporting_rules=rules,
        )
        conditions = dict(
            seed=seed,
            race_start=kind in {"race", "sprint"},
            formation=formation,
            ambient=ambient,
            track_c=track_c,
            water_mm=water_mm,
            drs_enabled=drs_enabled,
            weather=weather,
            rules=rules,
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
    def for_event(
        cls,
        state,
        event_id,
        entries=None,
        *,
        grid_id=None,
        options=None,
        previous_session=None,
        **conditions,
    ):
        """Resolve the calendar layout and admit dated career serials in grid order."""
        world = lineup_for(state)
        event = next((e for e in world["events"] if e["id"] == event_id), None)
        if (
            not event
            or not event_layout(event)
            or not event["start"] <= state["date"] <= event["end"]
        ):
            raise ValueError("No circuit session on the career date for this event")
        preparation = state.get("race_preparation", {}).get(event_id, {})
        if conditions.get("kind") in {"race", "sprint"} and preparation:
            grids = preparation["grids"]
            kind = conditions["kind"]
            default = (
                {"f1": "SQ", "f2": "sprint", "f3": "sprint"}
                if kind == "sprint"
                else {"f1": "Q", "wec": "race", "f2": "Q1", "f3": "Q1"}
            ).get(event["series"])
            grid_id = grid_id or default
            if (default and grid_id != default) or (
                not default and grid_id not in {"R1", "R2", "R3", "A/B", "A/C", "B/C"}
            ):
                raise ValueError("Select the grid for this championship and race")
            if grid_id not in grids or not grids[grid_id]:
                raise ValueError("Select a published qualifying grid for this race")
            order = grids[grid_id]
            if entries is not None and set(entries) - set(order):
                raise ValueError("Entry absent from qualifying grid")
            if entries is None:
                entries = [
                    eid
                    for eid in order
                    if all(
                        components.serviceable(state, serial)
                        for serial in components.mounting(state, eid).values()
                    )
                ]
                if not entries:
                    raise ValueError(
                        "No technically serviceable entries on the qualifying grid"
                    )
            else:
                entries = [eid for eid in order if eid in entries]
            if not previous_session and preparation.get("previous"):
                previous_session = cls.resume(preparation["previous"])
                conditions.setdefault("weekend_start_s", preparation["clock"])
        if entries is None:
            raise ValueError("Admission requires entries or a published grid")
        field = []
        for entry in entries:
            opt = dict((options or {}).get(entry, {}))
            prepared = preparation.get("entries", {}).get(entry)
            if prepared:
                locked = preparation.get("locked", {}).get(entry)
                if locked and any(
                    components.mounting(state, entry).get(k) != serial
                    for k, serial in locked["mounted"].items()
                    if k != "tyre"
                ):
                    raise ValueError("Parc ferme restricts component changes")
                if locked and any(
                    locked["setup"].get(k) != v for k, v in opt.get("setup", {}).items()
                ):
                    raise ValueError("Parc ferme restricts setup changes")
                opt["setup"] = (
                    locked["setup"] if locked else prepared["setup"]
                ) | opt.get("setup", {})
            if world["entries"][entry]["championship"] != event["series"]:
                raise ValueError("Entry is outside event series")
            field.append(
                career_vehicle(
                    state,
                    entry,
                    wet=conditions.get("water_mm", 0) > 0,
                    **{
                        k: v
                        for k, v in opt.items()
                        if k not in {"allowed_spares", "fitting_window"}
                    },
                )
            )
            if "fitting_window" in opt:
                field[-1]["fitting_window"] = opt["fitting_window"]
            if "allowed_spares" in opt:
                field[-1]["spares"] = {
                    k: v
                    for k, v in field[-1]["spares"].items()
                    if k in opt["allowed_spares"]
                }
            field[-1]["parc_ferme"] = entry in preparation.get("locked", {})
        if event["series"] == "wec" and conditions.get("kind") == "race":
            conditions.setdefault(
                "duration_s", int(event["format"].removesuffix("h")) * 3600
            )
        # The opening stock often has only one shared spare per team. Nominate a
        # rain set for an unallocated serial, preserving used sets and team orders.
        nominations = {}
        for opt in (options or {}).values():
            for serial, name in (opt.get("spare_compounds") or {}).items():
                if nominations.setdefault(serial, name) != name:
                    raise ValueError("Conflicting nominations for shared tyre serial")
        for car in sorted(field, key=lambda row: row["entry"]):
            reserve = next(iter(sorted(car["spares"])), None)
            for serial, spare in car["spares"].items():
                if serial in car.get("prior_sets", {}):
                    continue
                default = spare["compound"]
                if serial == reserve:
                    default = (
                        "wet"
                        if car["compound"] != "wet"
                        else compounds(car["category"])[0]
                    )
                spare["compound"] = nominations.setdefault(serial, default)
        conditions.setdefault("seed", state["setup"]["seed"])
        kind = conditions.get("kind", "test")
        days = (
            date.fromisoformat(state["date"]) - date.fromisoformat(event["start"])
        ).days
        hours = {"test": 9, "practice": 10, "qualifying": 16, "sprint": 12, "race": 15}
        conditions.setdefault(
            "weekend_id", f"{event['series']}/{event['start']}/{event_id}"
        )
        conditions.setdefault("session_id", f"{event_id}/{state['date']}/{kind}")
        # The calendar has day precision. Use a stable minute within the published
        # session hour unless the caller supplies the actual weekend start time.
        minute = (
            int.from_bytes(
                sha256(conditions["session_id"].encode()).digest()[:2], "big"
            )
            % 60
        )
        conditions.setdefault(
            "weekend_start_s", days * 86400 + hours[kind] * 3600 + minute * 60
        )
        if previous_session is not None and preparation:
            previous = previous_session.checkpoint()
            elapsed = (
                conditions["weekend_start_s"]
                - previous["config"]["weekend_start_s"]
                - previous["native"]["tick"] * TICK_US / 1e6
            )
            if elapsed >= 0:
                from math import exp

                ambient = conditions.get("ambient", 22.0)
                for car in field:
                    last = previous["native"]["states"].get(car["entry"])
                    handover = (
                        preparation.get("entries", {})
                        .get(car["entry"], {})
                        .get("handover")
                    )
                    if handover and not last:
                        last = handover
                    parked = (
                        conditions["weekend_start_s"] - handover["at_s"]
                        if handover
                        else elapsed
                    )
                    if last:
                        car["start"]["energy"] = min(
                            last["energy"], car["spec"]["battery_kj"]
                        )
                        car["start"]["coolant"] = ambient + (
                            last["coolant"] - ambient
                        ) * exp(-parked / 1200)
                    for tyre_set in car["prior_sets"].values():
                        for wheel in tyre_set["tyres"]:
                            for channel, tau in (("surface", 240), ("core", 900)):
                                wheel[channel] = ambient + (
                                    wheel[channel] - ambient
                                ) * exp(-parked / tau)
        session = cls(event_layout(event), field, **conditions)
        if previous_session is not None:
            with previous_session._lock:
                before, after = previous_session._config, session._config
                if any(
                    before[key] != after[key]
                    for key in ("weekend_id", "layout_id", "layout_version", "seed")
                ):
                    raise ValueError(
                        "Surface handover requires the same event, layout and weather seed"
                    )
                offset = after["weekend_start_s"] - before["weekend_start_s"]
                session._native.inherit_surface(previous_session._native, offset)
        return session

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

    def surface(self, station_m, offset_m, *, pit=False):
        with self._lock:
            return self._native.surface(station_m, offset_m, pit)

    def forecast(self, station_m, horizon_s):
        with self._lock:
            return self._native.forecast(station_m, horizon_s)

    def request_review(self, case_id, entry):
        with self._lock:
            self._native.review(case_id, entry)

    def race_control(self):
        with self._lock:
            return self._native.race_control()

    def classification(self):
        with self._lock:
            return self._native.classification()

    def checkpoint(self):
        with self._lock:
            return dict(
                version=1,
                physics_revision=9,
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
            6,
            7,
            8,
            9,
        }:
            raise ValueError("Unsupported race physics checkpoint")
        if (
            saved.get("physics_revision", 1) >= 6
            and saved["native"]["version"] != saved["physics_revision"] - 1
        ):
            raise ValueError("Missing world state in current checkpoint")
        config = deepcopy(saved["config"])
        if saved.get("physics_revision", 1) < 6:
            config.setdefault("weather", {})
        result = cls(**config)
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
            context.technical_regulation or context.regulation,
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

        if (
            context.technical_regulation
            and context.regulation != self._config["sporting_rules"]["id"]
        ):
            raise ValueError("Sporting regulation differs from the session bulletin")
        crew = vehicle["service"]["drivers"]
        driver = crew[driver_index]["id"] if crew else None
        if (
            context.person is not None
            and driver
            and context.person not in (crew[0]["id"], driver)
        ):
            raise ValueError("Statistics driver differs from frozen admission")
        return context.model_copy(update={"person": driver or context.person})

    def result_facts(self, contexts):
        """Stable #35 result keys are (session, entry), including non-finishers."""
        with self._lock:
            rows = self._native.classification()
            native = self._native.checkpoint()
        if (
            not self._config["sporting_rules"]["active"]
            or any(row["status"] == "running" for row in rows)
            or any(
                case["status"] == 0 or case["review_pending"]
                for case in native["world"]["cases"]
            )
        ):
            raise ValueError("Classification is provisional")
        cars = {car["entry"]: car for car in self._config["field"]}
        for row in rows:
            car = cars[row["entry"]]
            s = native["states"][car["entry"]]
            driver = s["stop"]["driver"]
            ctx = self._driver_context(car, contexts[car["entry"]], driver)
            drove = sorted({0, driver, *(int(i) for i in s["resting"])})
            crew = [car["service"]["drivers"][i]["id"] for i in drove]
            yield Fact(
                version=1,
                day=car["day"],
                access="public",
                data=dict(
                    kind="entry-result",
                    context=ctx,
                    place=row["place"] or None,
                    status=row["status"],
                    crew=crew,
                    sporting_regulation=self._config["sporting_rules"]["id"],
                    class_place=row["class_place"] or None,
                    completed_laps=row["laps"],
                    adjusted_us=round(row["adjusted_s"] * 1e6),
                    retired=s["retired"],
                ),
            )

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
            if event["kind"] == "time-hold-complete":
                continue  # Native work-clock trigger, published as penalty-served.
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
            if event["kind"] in {"weather", "flag", "sc-gathered", "race-ended"}:
                scope = context.model_dump(
                    include=set(SessionScope.model_fields)
                    - set(FactContext.model_fields)
                )
                code = event["cause"] or event["kind"]
                identity = (
                    context.session,
                    event["kind"],
                    code,
                    event["other"],
                    end_us,
                )
                yield Fact(
                    version=1,
                    day=vehicle["day"],
                    access="public",
                    data=dict(
                        kind="weather"
                        if event["kind"] == "weather"
                        else "race-control",
                        context=scope,
                        sporting_regulation=self._config["sporting_rules"]["id"],
                        code=code,
                        at_us=end_us,
                        source_id="direction/"
                        + sha256(repr(identity).encode()).hexdigest(),
                        measurements=[
                            dict(quantity=k, unit=channel_identity(k)[2], value=v)
                            for k, v in event["measurements"].items()
                        ],
                    ),
                )
                continue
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
                case_event = code in {
                    "investigation",
                    "steward-decision",
                    "steward-review",
                    "penalty-hold",
                    "penalty-served",
                    "penalty-deferred",
                }
                if case_event:
                    kind = "penalty"
                if slot or code == "setup-fitted":
                    kind = "technical-event"
                elif code == "driver-change":
                    kind = "stint"
                elif not internal and (
                    code.startswith("pit-") or code == "unsafe-release-held"
                ):
                    kind = "pit-stop"
                source = sha256(
                    repr((context.session, entry, event["other"], end_us)).encode()
                ).hexdigest()
                if (
                    slot
                    or case_event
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
                    if case_event:
                        identity += (event["cause"],)
                    source = sha256(repr(identity).encode()).hexdigest()
                inquiry = (
                    "case/"
                    + sha256(
                        repr((context.session, event["sequence"])).encode()
                    ).hexdigest()
                )
                measures = event["measurements"]
                if code in {"contact", "investigation"}:
                    # Brake traces remain private telemetry. Publish timing and video evidence.
                    measures = {
                        k: v for k, v in measures.items() if not k.endswith("_brake")
                    }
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
                    sporting_regulation=self._config["sporting_rules"]["id"]
                    if case_event or code == "entry-flag"
                    else None,
                    source_id=inquiry
                    if code == "investigation"
                    else source
                    if code == "contact"
                    else f"{code}/{source}",
                    at_us=end_us,
                    related_event=inquiry
                    if case_event and code != "investigation"
                    else None,
                    code="vehicle-contact"
                    if code == "contact"
                    else f"{code}/{event['cause']}"
                    if event["cause"] and code != "pit-exit"
                    else code,
                    other_entry=event["other"] if event["other"] in entries else None,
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

    def channel_blocks(self, batch, contexts, *, period_ticks, time_unit_us=TICK_US):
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
                    vehicle, ctx, list(group), set_idx, period_ticks, time_unit_us
                )

    @staticmethod
    def _blocks(vehicle, context, rows, set_idx, period_ticks, time_unit_us):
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
                    first_us=int(chunk[0][0]) * time_unit_us,
                    period_us=period_ticks * time_unit_us,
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
        "mm_h": "mm/h",
        "mm": "mm",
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

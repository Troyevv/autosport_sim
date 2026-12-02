#include "world_bindings.hpp"
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <cmath>
#include <memory>

namespace py = pybind11;
using namespace race;
using namespace pybind11::literals;
namespace {
double number(py::handle obj) {
    auto n = obj.cast<double>();
    if (!std::isfinite(n) || std::abs(n) > 1e8)
        throw std::invalid_argument("invalid physical scalar");
    return n;
}
Driver driver(const py::dict &data, const std::string &category) {
    Driver x;
    x.id = data["id"].cast<std::string>();
    if (x.id.empty())
        throw std::invalid_argument("missing driver identity");
    x.category = category;
    auto fraction = [&](const char *name) {
        double v = number(data[name]);
        if (v < 0 || v > 1)
            throw std::invalid_argument("driver parameter outside 0..1");
        return v;
    };
    x.pace = fraction("pace");
    x.braking = fraction("braking");
    x.cornering = fraction("cornering");
    x.attack = fraction("attack");
    x.defence = fraction("defence");
    x.consistency = fraction("consistency");
    x.tyres = fraction("tyres");
    x.rain = fraction("rain");
    x.feedback = fraction("feedback");
    x.endurance = fraction("endurance");
    x.trail = fraction("trail");
    x.balance = fraction("balance");
    x.exit = fraction("exit");
    x.kerb = fraction("kerb");
    x.care = fraction("care");
    x.risk = fraction("risk");
    x.smooth = fraction("smooth");
    x.fast_bends = fraction("fast_bends");
    x.resolve = fraction("resolve");
    x.ambition = fraction("ambition");
    x.adaptability = fraction("adaptability");
    x.experience = fraction("experience");
    x.familiarity = fraction("familiarity");
    x.confidence = fraction("confidence");
    x.fatigue = fraction("fatigue");
    x.launch = fraction("launch");
    x.fuel_use = fraction("fuel_use");
    x.pressure = fraction("pressure");
    x.judgement = fraction("judgement");
    return x;
}

template <class M, class Visitor> void mind_fields(M &x, Visitor visit) {
    visit("rng", x.rng);
    visit("roll_speed", x.roll_speed);
    visit("crawl_speed", x.crawl_speed);
    visit("crawl_steer", x.crawl_steer);
    visit("brake_ceiling", x.brake_ceiling);
    visit("wheelspin", x.wheelspin);
    visit("radio_line", x.radio_line);
    visit("radio_deploy", x.radio_deploy);
    visit("target_d", x.target_d);
    visit("defence_line", x.defence_line);
    visit("defended", x.defended);
    visit("crossed", x.crossed);
    visit("switching", x.switching);
    visit("launch_pending", x.launch_pending);
    visit("neutralised", x.neutralised);
    visit("target", x.target);
    visit("rival", x.rival);
    visit("position", x.position);
    visit("tactic", x.tactic);
    visit("next_scan", x.next_scan);
    visit("attack_ticks", x.attack_ticks);
    visit("retry_tick", x.retry_tick);
    visit("rival_until", x.rival_until);
    visit("release_tick", x.release_tick);
    visit("error_until", x.error_until);
    visit("blocked_ticks", x.blocked_ticks);
    visit("green_tick", x.green_tick);
    visit("wake", x.wake);
    visit("lock", x.lock);
    visit("last_brake", x.last_brake);
    visit("lane", x.lane);
    visit("blend", x.blend);
    visit("speed_limit", x.speed_limit);
    visit("brake_preview", x.brake_preview);
    visit("pedal_limit", x.pedal_limit);
    visit("deploy", x.deploy);
    visit("gap", x.gap);
    visit("lead_v", x.lead_v);
    visit("sense_time", x.sense_time);
    visit("grip_estimate", x.grip_estimate);
    visit("attention", x.attention);
    visit("confidence", x.confidence);
    visit("fatigue", x.fatigue);
    visit("tension", x.tension);
    visit("composure", x.composure);
    visit("familiarity", x.familiarity);
    visit("previous_throttle", x.previous_throttle);
    visit("side", x.side);
    visit("miss", x.miss);
    visit("launch_slip", x.launch_slip);
    visit("rolling", x.rolling);
    visit("jam", x.jam);
    visit("started", x.started);
    visit("formation_done", x.formation_done);
    visit("stalled", x.stalled);
    visit("cranking", x.cranking);
    visit("error_active", x.error_active);
}

Spec specification(const py::dict &data) {
    Spec x{};
    x.id = data["id"].cast<std::string>();
#define NUMBER(key) x.key = number(data[#key])
    NUMBER(length);
    NUMBER(width);
    NUMBER(height);
    NUMBER(wheelbase);
    NUMBER(cg_height);
    NUMBER(front_weight);
    NUMBER(driver_mass);
    NUMBER(dry_mass);
    NUMBER(power_kw);
    NUMBER(torque_nm);
    NUMBER(heat_kw);
    NUMBER(bsfc);
    NUMBER(flow_kg_s);
    NUMBER(radiator_kw);
    NUMBER(inlet);
    NUMBER(radiator_inlet);
    NUMBER(base_drag);
    x.front_area = data.contains("front_area") ? data["front_area"].cast<double>() : 0.;
    if (!(x.front_area >= 0 && x.front_area < 10))
        throw std::invalid_argument("invalid front wing");
    NUMBER(wing_area);
    NUMBER(wing_drag);
    NUMBER(floor_area);
    NUMBER(spring_rate);
    NUMBER(tyre_rate);
    NUMBER(static_mm);
    NUMBER(design_mm);
    NUMBER(brake_nm);
    NUMBER(radius);
    NUMBER(mu);
    NUMBER(efficiency);
    NUMBER(input_nm);
    NUMBER(first_ratio);
    NUMBER(top_ratio);
    NUMBER(final_drive);
    NUMBER(redline);
    NUMBER(shift_s);
    NUMBER(gear_heat);
    NUMBER(motor_kw);
    NUMBER(battery_kj);
    NUMBER(deploy_floor);
    NUMBER(lap_deploy_kj);
    NUMBER(lap_regen_kj);
    NUMBER(low_c);
    NUMBER(high_c);
    NUMBER(wear_rate);
    NUMBER(warmup_kj);
    NUMBER(max_load);
    NUMBER(water_flow);
    NUMBER(wing);
    NUMBER(ride_mm);
    NUMBER(spring);
    NUMBER(antiroll);
    NUMBER(differential);
    NUMBER(bias);
    NUMBER(cooling);
    NUMBER(compound_grip);
    NUMBER(compound_wear);
    NUMBER(compound_drain);
    NUMBER(tread_mm);
#undef NUMBER
#define READ(key) x.key = data[#key].cast<decltype(x.key)>()
    READ(cold_kpa);
    READ(gears);
    READ(abs);
    READ(drs);
    READ(kart);
    for (double v :
         {x.power_kw,   x.radius,   x.radiator_inlet, x.static_mm, x.design_mm,   x.spring_rate,
          x.tyre_rate,  x.spring,   x.first_ratio,    x.top_ratio, x.final_drive, x.redline,
          x.efficiency, x.bsfc,     x.max_load,       x.tread_mm,  x.warmup_kj,   x.mu,
          x.input_nm,   x.torque_nm})
        if (v <= 0)
            throw std::invalid_argument("non-positive vehicle parameter");
    for (double value : x.cold_kpa)
        if (!(value >= 40 && value <= 250))
            throw std::invalid_argument("invalid cold pressure");
    if (x.high_c <= x.low_c || x.battery_kj < 0 || x.motor_kw < 0 || x.water_flow < 0 ||
        x.brake_nm < 0)
        throw std::invalid_argument("invalid component limits");
    return x;
}
ServiceRequest jobs(const py::dict &data) {
    ServiceRequest x{};
    READ(box);
    if (data.contains("garage")) READ(garage);
    READ(repair);
    READ(driver);
    READ(tyres);
    READ(fuel);
    if (data.contains("wing")) READ(wing);
    if (data.contains("bias")) READ(bias);
    if (data.contains("cooling")) READ(cooling);
    return x;
}
py::dict encode(const ServiceRequest &x) {
    return py::dict("box"_a = x.box, "garage"_a = x.garage, "repair"_a = x.repair, "driver"_a = x.driver,
                    "tyres"_a = x.tyres, "fuel"_a = x.fuel, "wing"_a = x.wing, "bias"_a = x.bias, "cooling"_a = x.cooling);
}
Control command(const py::dict &data) {
    Control x;
    if (data.contains("service"))
        x.service = jobs(data["service"].cast<py::dict>());
    if (data.contains("load_limit"))
        READ(load_limit);
    if (data.contains("flag"))
        READ(flag);
    if (data.contains("clutch"))
        READ(clutch);
    if (data.contains("push"))
        READ(push);
    if (data.contains("reverse"))
        READ(reverse);
    if (data.contains("ignition"))
        READ(ignition);
    READ(automatic);
    READ(gear);
    READ(throttle);
    READ(brake);
    READ(steer);
    READ(deploy);
    READ(preference);
    READ(drs);
    return x;
}
#define WRITE(key) data[#key] = x.key
py::dict encode(const Control &x) {
    py::dict data;
    WRITE(flag);
    WRITE(load_limit);
    data["service"] = encode(x.service);
    WRITE(clutch);
    WRITE(push);
    WRITE(ignition);
    WRITE(reverse);
    WRITE(automatic);
    WRITE(gear);
    WRITE(throttle);
    WRITE(brake);
    WRITE(steer);
    WRITE(deploy);
    WRITE(preference);
    WRITE(drs);
    return data;
}
Tyre tyre(const py::dict &data) {
    Tyre x{};
    READ(surface);
    READ(core);
    READ(wear);
    READ(degradation);
    READ(grain);
    READ(blister);
    READ(flat);
    READ(cycles);
    READ(hot);
    READ(punctured);
    return x;
}
py::dict encode(const Tyre &x) {
    py::dict data;
    WRITE(surface);
    WRITE(core);
    WRITE(wear);
    WRITE(degradation);
    WRITE(grain);
    WRITE(blister);
    WRITE(flat);
    WRITE(cycles);
    WRITE(hot);
    WRITE(punctured);
    return data;
}
std::array<Tyre, 4> tyres(const py::dict &data) {
    auto items = data["tyres"].cast<std::array<py::dict, 4>>();
    return {tyre(items[0]), tyre(items[1]), tyre(items[2]), tyre(items[3])};
}
Part part(const py::dict &data) {
    Part x;
    READ(distance);
    READ(temperature);
    READ(wear);
    READ(damage);
    READ(hazard_left);
    READ(failed);
    READ(diagnosed);
    return x;
}
py::dict encode(const Part &x) {
    py::dict data;
    WRITE(distance);
    WRITE(temperature);
    WRITE(wear);
    WRITE(damage);
    WRITE(hazard_left);
    WRITE(failed);
    WRITE(diagnosed);
    return data;
}
ServiceConfig service(const py::dict &row) {
    auto data = row["service"].cast<py::dict>();
    ServiceConfig x;
    READ(team);
    READ(bay);
    READ(offset);
    READ(limit);
    READ(tank);
    READ(fuel_rate);
    READ(wheel_time);
    READ(handover);
    READ(skill);
    READ(precision);
    READ(cohesion);
    READ(fatigue);
    READ(allowed);
    READ(serial_fuel);
    if (data.contains("garage_access")) READ(garage_access);
    if (data.contains("timed_qualifying")) READ(timed_qualifying);
    if (data.contains("fitting_start")) READ(fitting_start);
    if (data.contains("fitting_end")) READ(fitting_end);
    if (data.contains("setup_work")) READ(setup_work);
    auto fitted = data["fitted"].cast<py::dict>();
    for (int i = 0; i < slot_count; ++i) {
        if (!fitted.contains(slots[i]))
            continue;
        auto f = fitted[slots[i]].cast<py::dict>();
        x.fitted[i] = {f["serial"].cast<std::string>(), number(f["life"]),
                       part(f["initial"].cast<py::dict>()), f["defect"].cast<int>()};
    }
    for (auto item : data["drivers"])
        x.drivers.push_back(driver(item.cast<py::dict>(), row["category"].cast<std::string>()));
    for (auto item : data["sets"]) {
        auto set = item.cast<py::dict>();
        x.sets.push_back({set["serial"].cast<std::string>(), number(set["grip"]),
                          number(set["wear"]), number(set["drain"]), number(set["shift"]),
                          number(set["tread"]), part(set["initial"].cast<py::dict>()), tyres(set),
                          set["defect"].cast<int>()});
    }
    return x;
}
template <class S, class V> void stop_fields(S &s, V visit) {
    visit("fuel_from", s.fuel_from);
    visit("fuel_until", s.fuel_until);
    visit("fuel_added", s.fuel_added);
    visit("wheels_at", s.wheels_at);
    visit("repair_at", s.repair_at);
    visit("driver_at", s.driver_at);
    visit("ready", s.ready);
    visit("entered", s.entered);
    visit("started", s.started);
    visit("end", s.end);
    visit("reference_s", s.reference_s);
    visit("entry_time", s.entry_time);
    visit("clean_entry", s.clean_entry);
    visit("clean_transit", s.clean_transit);
    visit("measured_reference", s.measured_reference);
    visit("service_s", s.service_s);
    visit("queue_s", s.queue_s);
    visit("crew_fatigue", s.crew_fatigue);
    visit("waiting", s.waiting);
    visit("unsafe", s.unsafe);
    visit("mounted", s.mounted);
    visit("driver", s.driver);
    visit("rng", s.rng);
}
std::vector<Order> queue(const py::list &items) {
    std::vector<Order> out;
    for (auto item : items) {
        auto d = item.cast<py::dict>();
        out.push_back({d["tick"].cast<std::int64_t>(), d["entry"].cast<std::string>(),
                       command(d["command"].cast<py::dict>())});
    }
    return out;
}
py::dict encode(const State &x) {
    py::dict data;
    py::dict parts, stop, removed;
    for (int i = 0; i < slot_count; ++i)
        parts[slots[i]] = encode(x.parts[i]);
    stop_fields(x.stop, [&](auto name, const auto &v) { stop[name] = v; });
    stop["jobs"] = encode(x.stop.jobs);
    stop["phase"] = int(x.stop.phase);
    for (const auto &[idx, set] : x.removed) {
        py::list wheels;
        for (auto &t : set)
            wheels.append(encode(t));
        removed[py::str(std::to_string(idx))] =
            py::dict("tyres"_a = wheels, "part"_a = encode(x.removed_parts.at(idx)));
    }
    py::dict resting;
    for (const auto &[idx, m] : x.resting) {
        py::dict prior;
        mind_fields(m, [&](auto name, const auto &v) { prior[name] = v; });
        resting[py::str(std::to_string(idx))] = prior;
    }
    data["sport"] = sporting_state(x.sport);
    data["resting"] = resting;
    data["parts"] = parts;
    data["stop"] = stop;
    data["removed"] = removed;
    data["road"] = int(x.cursor.road);
    WRITE(retired);
    WRITE(technical_sequence);
    WRITE(fitted_wing);
    WRITE(fitted_bias);
    WRITE(fitted_cooling);
    WRITE(d);
    WRITE(v);
    WRITE(lateral_v);
    WRITE(heading);
    WRITE(fuel);
    WRITE(energy);
    WRITE(coolant);
    WRITE(ax);
    WRITE(ay);
    WRITE(shift_left);
    WRITE(used_kj);
    WRITE(recovered_kj);
    WRITE(completed_laps);
    WRITE(last_gate_index);
    WRITE(distance);
    WRITE(last_gate);
    WRITE(gear);
    WRITE(contacted);
    WRITE(reversing);
    WRITE(detection_time);
    WRITE(split_times);
    WRITE(eligible);
    WRITE(contact_peers);
    py::dict mind;
    mind_fields(x.mind, [&](auto name, const auto &value) { mind[name] = value; });
    data["driver_state"] = mind;
    data["s"] = x.cursor.s;
    data["lap"] = x.cursor.lap;
    data["command"] = encode(x.command);
    py::list wheels;
    for (const auto &t : x.tyres)
        wheels.append(encode(t));
    data["tyres"] = wheels;
    return data;
}
State decode(const py::dict &data, const Vehicle &car, int version) {
    bool legacy = version == 1;
    State x = car.state;
    if (version >= 7) { READ(fitted_wing); READ(fitted_bias); }
    if (version >= 8) READ(fitted_cooling);
    if (version >= 5)
        x.sport = load_sport(data["sport"].cast<py::dict>(), version);
    READ(d);
    READ(v);
    READ(lateral_v);
    READ(heading);
    READ(fuel);
    READ(energy);
    READ(coolant);
    READ(ax);
    READ(ay);
    READ(shift_left);
    READ(used_kj);
    READ(recovered_kj);
    READ(completed_laps);
    READ(last_gate_index);
    READ(distance);
    READ(last_gate);
    READ(gear);
    READ(contacted);
    if (!legacy)
        READ(reversing);
    READ(detection_time);
    READ(split_times);
    READ(eligible);
    READ(contact_peers);
    x.mind = car.state.mind;
    if (!legacy) {
        auto mind = data["driver_state"].cast<py::dict>();
        mind_fields(x.mind, [&](auto name, auto &value) {
            value = mind[name].template cast<std::decay_t<decltype(value)>>();
            if constexpr (std::is_floating_point_v<std::decay_t<decltype(value)>>)
                if (!std::isfinite(value))
                    throw std::invalid_argument("non-finite driver state");
        });
    }
    if (legacy && x.distance > 0)
        x.mind.started = true;
    x.cursor = {Road::circuit, data["s"].cast<double>(), data["lap"].cast<std::int64_t>()};
    if (version >= 3) {
        auto parts = data["parts"].cast<py::dict>();
        for (int i = 0; i < slot_count; ++i)
            x.parts[i] = part(parts[slots[i]].cast<py::dict>());
        auto stop = data["stop"].cast<py::dict>();
        x.stop.phase = static_cast<Phase>(stop["phase"].cast<int>());
        stop_fields(x.stop, [&](auto name, auto &v) {
            v = stop[name].template cast<std::decay_t<decltype(v)>>();
        });
        x.stop.jobs = jobs(stop["jobs"].cast<py::dict>());
        x.cursor.road = static_cast<Road>(data["road"].cast<int>());
        READ(retired);
        READ(technical_sequence);
        for (auto item : data["resting"].cast<py::dict>()) {
            int idx = std::stoi(item.first.cast<std::string>());
            if (idx < 0 || size_t(idx) >= car.spec.service.drivers.size() || idx == x.stop.driver)
                throw std::invalid_argument("invalid reserve driver");
            auto prior = item.second.cast<py::dict>();
            mind_fields(x.resting[idx], [&](auto name, auto &v) {
                v = prior[name].template cast<std::decay_t<decltype(v)>>();
                if constexpr (std::is_floating_point_v<std::decay_t<decltype(v)>>)
                    if (!std::isfinite(v))
                        throw std::invalid_argument("invalid reserve driver memory");
            });
        }
        for (auto item : data["removed"].cast<py::dict>()) {
            int idx = std::stoi(item.first.cast<std::string>());
            auto set = item.second.cast<py::dict>();
            x.removed.emplace(idx, tyres(set));
            x.removed_parts.emplace(idx, part(set["part"].cast<py::dict>()));
        }
    } else {
        for (int i = 0; i < slot_count; ++i)
            if (car.spec.service.fitted[i].life > 0) {
                x.parts[i].distance += x.distance;
                x.parts[i].wear =
                    std::min(1., x.parts[i].wear + x.distance / car.spec.service.fitted[i].life);
            }
    }
    x.command = command(data["command"].cast<py::dict>());
    x.tyres = tyres(data);
    if (version < 3) {
        auto &rubber = x.parts[tyre_set];
        rubber.temperature = rubber.wear = 0.;
        for (const auto &wheel : x.tyres) {
            rubber.temperature += .25 * wheel.core;
            rubber.wear = std::max(rubber.wear, wheel.wear);
        }
    }
    if (version == 3)
        for (int i = 0; i < slot_count; ++i)
            reserve_next_failure(x, static_cast<Slot>(i));
    return x;
}
#undef READ
#undef WRITE
} // namespace
void bind_dynamics(py::module_ &m) {
    py::class_<Dynamics> type(m, "Dynamics");
    world_methods(type);
    type.def(py::init([](const Track &track, const py::dict &conditions, const py::list &field) {
                 Conditions env{number(conditions["ambient"]),
                                number(conditions["track_c"]),
                                number(conditions["water_mm"]),
                                conditions["drs_enabled"].cast<bool>(),
                                conditions["unrestricted_drs"].cast<bool>(),
                                conditions["zones"].cast<std::vector<std::array<double, 2>>>(),
                                conditions["sectors"].cast<std::vector<double>>()};
                 env.seed =
                     conditions.contains("seed") ? conditions["seed"].cast<std::uint64_t>() : 0;
                 env.race_start =
                     conditions.contains("race_start") && conditions["race_start"].cast<bool>();
                 env.formation =
                     conditions.contains("formation") && conditions["formation"].cast<bool>();
                 if (conditions.contains("pit_apron"))
                     env.pit_apron = conditions["pit_apron"].cast<std::array<double, 2>>();
                 if (conditions.contains("barrier_zones"))
                     env.barrier_zones =
                         conditions["barrier_zones"].cast<std::vector<std::array<double, 2>>>();
                 configure_world(env, conditions);
                 std::vector<std::pair<Spec, Start>> entries;
                 for (auto item : field) {
                     auto row = item.cast<py::dict>(), start = row["start"].cast<py::dict>();
                     auto spec = specification(row["spec"].cast<py::dict>());
                     if (row.contains("driver"))
                         spec.driver = driver(row["driver"].cast<py::dict>(),
                                              row["category"].cast<std::string>());
                     if (row.contains("service"))
                         spec.service = service(row);
                     entries.emplace_back(std::move(spec),
                                          Start{number(start["s"]), number(start["d"]),
                                                number(start["v"]), number(start["fuel"]),
                                                number(start["energy"]), number(start["heading"]),
                                                tyres(start),
                                                start.contains("pit_release_tick")
                                                    ? start["pit_release_tick"].cast<int>() : -1,
                                                start.contains("coolant") ? number(start["coolant"]) : -273.15});
                 }
                 py::gil_scoped_release release;
                 return std::make_unique<Dynamics>(track, std::move(env), std::move(entries));
             }),
             py::keep_alive<1, 2>())
        .def("enqueue", [](Dynamics &d, const py::list &orders) { d.enqueue(queue(orders)); })
        .def("advance",
             [](Dynamics &d, int ticks, int stride) {
                 Batch batch;
                 {
                     py::gil_scoped_release release;
                     batch = d.advance(ticks, stride);
                 }
                 py::list events;
                 for (const auto &e : batch.events) {
                     py::dict event;
                     event["kind"] = e.kind;
                     event["entry"] = e.entry;
                     event["other"] = e.other;
                     event["time_s"] = e.time;
                     event["elapsed_s"] = e.elapsed;
                     event["lap"] = e.lap;
                     event["split_times_s"] = e.split_times;
                     event["sequence"] = e.sequence;
                     event["slot"] = e.slot;
                     event["cause"] = e.cause;
                     event["measurements"] = e.measures;
                     event["driver_index"] = e.driver;
                     event["set_index"] = e.mounted;
                     if (e.position)
                         event["position"] = e.position;
                     events.append(event);
                 }
                 py::dict result;
                 result["rows"] = batch.rows;
                 result["events"] = events;
                 return result;
             })
        .def("checkpoint",
             [](const Dynamics &d) {
                 py::dict data, states;
                 py::list orders;
                 for (const auto &c : d.cars())
                     states[py::str(c.spec.id)] = encode(c.state);
                 for (const auto &o : d.orders()) {
                     py::dict row;
                     row["tick"] = o.tick;
                     row["entry"] = o.entry;
                     row["command"] = encode(o.command);
                     orders.append(row);
                 }
                 data["version"] = 8;
                 data["world"] = world_checkpoint(d);
                 data["tick"] = d.tick();
                 data["states"] = states;
                 data["queue"] = orders;
                 return data;
             })
        .def("restore", [](Dynamics &d, const py::dict &checkpoint) {
            int version = checkpoint["version"].cast<int>();
            if (version < 1 || version > 8)
                throw std::invalid_argument("unsupported dynamics checkpoint");
            std::vector<State> states;
            auto saved = checkpoint["states"].cast<py::dict>();
            auto tick = checkpoint["tick"].cast<std::int64_t>();
            if (saved.size() != d.cars().size())
                throw std::invalid_argument("checkpoint field mismatch");
            for (const auto &c : d.cars())
                states.push_back(decode(saved[py::str(c.spec.id)].cast<py::dict>(), c, version));
            if (version == 3)
                for (auto &s : states)
                    if (s.retired)
                        cancel_retired_stop(s, tick);
                    else if (s.stop.phase == Phase::working && tick > s.stop.started)
                        s.stop.crew_fatigue = std::min(
                            1., s.stop.crew_fatigue +
                                    (double(tick) - double(s.stop.started) - 1.) * dt / 600.);
            d.restore(tick, std::move(states), queue(checkpoint["queue"].cast<py::list>()));
            if (version >= 5)
                load_world(d, checkpoint["world"].cast<py::dict>(), version);
        });
}

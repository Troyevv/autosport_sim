#include "dynamics.hpp"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace race {
double service_draw(Stop &);
namespace {
void require(bool ok, const char *reason) {
    if (!ok)
        throw std::invalid_argument(reason);
}
double unit(double v) { return std::clamp(v, 0., 1.); }
template <class T, class F> int find_index(const T &items, F match) {
    auto it = std::find_if(items.begin(), items.end(), match);
    return it == items.end() ? -1 : int(it - items.begin());
}
int set_index(const ServiceConfig &cfg, const std::string &id) {
    return find_index(cfg.sets, [&](auto &set) { return set.serial == id; });
}
int driver_index(const ServiceConfig &cfg, const std::string &id) {
    return find_index(cfg.drivers, [&](auto &driver) { return driver.id == id; });
}
Event &report(Vehicle &car, const char *kind, std::int64_t tick, Batch &batch,
              std::string reason = {}) {
    auto &s = car.state;
    auto &e =
        batch.events.emplace_back(Event{kind, car.spec.id, "", tick * dt, 0, s.completed_laps});
    e.cause = std::move(reason);
    e.driver = s.stop.driver;
    e.mounted = s.stop.mounted;
    return e;
}
double repair_work(const State &s, int i) {
    // At the box the crew can patch bodywork, resecure mounts or repair a leak;
    // a broken load-bearing structure or powertrain has already retired.
    return i == tyre_set || s.parts[i].wear >= 1. ? 0.
                                                  : s.parts[i].damage * (i == wing      ? 10
                                                                         : i == cooling ? 35
                                                                                        : 60);
}
void start_work(Vehicle &car, std::int64_t tick, Batch &batch) {
    auto &s = car.state;
    auto &stop = s.stop;
    const auto &cfg = car.spec.service;
    const auto &jobs = stop.jobs;
    if (s.sport.serving &&
        (s.sport.service_kind == Remedy::stop_go || s.sport.service_kind == Remedy::time)) {
        if (s.sport.flag == 6) {
            s.sport.hold_until = 0;
            return;
        }
        if (!s.sport.hold_until) {
            s.sport.hold_until = tick + std::int64_t(std::ceil(s.sport.hold_s / dt));
            auto &hold = report(car, "penalty-hold", tick, batch);
            hold.sequence = s.sport.serving;
            hold.measures = {{"hold_s", s.sport.hold_s}};
        }
        if (tick < s.sport.hold_until)
            return;
        s.sport.hold_complete = true;
        if (s.sport.service_kind == Remedy::time) {
            report(car, "time-hold-complete", tick, batch).sequence = s.sport.serving;
            return;
        }
        if (s.sport.service_kind == Remedy::stop_go) {
            stop.phase = Phase::release;
            return;
        }
    }
    double wheels = jobs.tyres.empty() ? 0. : cfg.wheel_time;
    double repair = 0.;
    if (jobs.repair)
        for (int i = 0; i < slot_count; ++i)
            repair += repair_work(s, i);
    double pace =
        (1.35 - .4 * cfg.skill) * (1.2 - .25 * cfg.cohesion) * (1 + .5 * stop.crew_fatigue);
    auto deadline = [&](double seconds) {
        return tick + static_cast<std::int64_t>(std::ceil(seconds / dt));
    };
    double fuel = jobs.fuel > 0 ? jobs.fuel / cfg.fuel_rate + 2 : 0.;
    double handover = jobs.driver.empty() ? 0. : cfg.handover * pace;
    double tools = (cfg.serial_fuel ? fuel : 0.) + pace;
    stop.fuel_from = deadline(1.);
    stop.fuel_until = std::max(stop.fuel_from + 1, deadline(fuel - 1.));
    stop.fuel_added = 0.;
    stop.driver_at = deadline(handover);
    stop.wheels_at = deadline(tools + wheels * pace);
    stop.repair_at = deadline(tools + (wheels + repair) * pace);
    double adjustment = (jobs.wing ? 42. : 0.) + (jobs.bias ? 18. : 0.) + (jobs.cooling ? 35. : 0.);
    double seconds = adjustment * pace + std::max({handover, fuel, tools + (wheels + repair) * pace});
    double error =
        (1. - cfg.precision) * (.15 + .45 * stop.crew_fatigue + .25 * (1. - cfg.cohesion));
    if (service_draw(stop) < error) {
        double rework = pace * (2. + service_draw(stop) * (3. + wheels));
        seconds += rework;
        const char *reason = wheels > 0     ? "wheel-fastener"
                             : repair > 0   ? "repair-recheck"
                             : fuel > 0     ? "hose-coupling"
                             : handover > 0 ? "harness-recheck"
                                            : "inspection-retry";
        report(car, "pit-rework", tick, batch, reason).measures = {{"delay_s", rework}};
    }
    stop.started = tick;
    stop.end = tick + std::max<std::int64_t>(1, std::ceil(seconds / dt));
    stop.phase = Phase::working;
    report(car, "pit-service-start", tick, batch);
}
void work(Vehicle &car, std::int64_t tick, Batch &batch) {
    auto &s = car.state;
    auto &stop = s.stop;
    auto &cfg = car.spec.service;
    auto &jobs = stop.jobs;
    if (jobs.repair && tick == stop.repair_at)
        for (int i = 0; i < slot_count; ++i) {
            if (repair_work(s, i) == 0.)
                continue;
            auto &part = s.parts[i];
            // Abrasion and fatigue life cannot be recovered by repairing impact damage.
            part.damage = 0;
            part.failed = false;
            part.diagnosed = part.wear > .8;
            auto &e = report(car, "component-repair", tick, batch, "pit-repair");
            e.slot = slots[i];
            e.measures = {{"distance_m", part.distance}, {"wear", part.wear}};
        }
    if (!jobs.tyres.empty() && tick == stop.wheels_at) {
        s.removed[stop.mounted] = s.tyres;
        s.removed_parts[stop.mounted] = s.parts[tyre_set];
        stop.mounted = set_index(cfg, jobs.tyres);
        auto &part = s.parts[tyre_set];
        if (s.removed.contains(stop.mounted)) {
            s.tyres = s.removed.at(stop.mounted);
            part = s.removed_parts.at(stop.mounted);
            s.removed.erase(stop.mounted);
            s.removed_parts.erase(stop.mounted);
        } else {
            part = cfg.sets[stop.mounted].initial;
            if (part.hazard_left == 0 && !part.failed)
                part.hazard_left = -std::log(service_draw(stop));
            s.tyres = cfg.sets[stop.mounted].wheels;
        }
        apply_condition(car);
        car.profile.mass_bin = -1;
        auto &e = report(car, "tyre-change", tick, batch);
        e.slot = slots[tyre_set];
    }
    if (jobs.fuel > 0 && tick > stop.fuel_from && tick <= stop.fuel_until) {
        double transferred =
            tick == stop.fuel_until
                ? jobs.fuel
                : jobs.fuel * (double(tick - stop.fuel_from) / (stop.fuel_until - stop.fuel_from));
        s.fuel += transferred - stop.fuel_added;
        stop.fuel_added = transferred;
    }
    if (!jobs.driver.empty() && tick == stop.driver_at) {
        int position = s.mind.position;
        s.resting[stop.driver] = s.mind;
        s.resting[stop.driver].sense_time = tick * dt; // actual start of rest
        stop.driver = driver_index(cfg, jobs.driver);
        car.spec.driver = cfg.drivers[stop.driver];
        s.mind = {};
        Conditions running{};
        running.seed = car.seed;
        initialise_driver(car, running);
        if (auto it = s.resting.find(stop.driver); it != s.resting.end()) {
            auto &old = it->second;
            s.mind.rng = old.rng;
            s.mind.confidence = old.confidence;
            s.mind.attention = old.attention;
            s.mind.composure = old.composure;
            s.mind.tension = old.tension;
            s.mind.grip_estimate = old.grip_estimate;
            s.mind.familiarity = old.familiarity;
            s.mind.fatigue = std::max(0., old.fatigue - (tick * dt - old.sense_time) / 14400.);
            s.resting.erase(it);
        }
        s.mind.position = position;
        s.mind.next_scan = tick;
        s.mind.sense_time = tick * dt;
        report(car, "driver-change", tick, batch);
    }
    if (tick < stop.end)
        return;
    if (jobs.wing || jobs.bias || jobs.cooling) {
        if (jobs.wing) s.fitted_wing = jobs.wing;
        if (jobs.bias) s.fitted_bias = jobs.bias;
        if (jobs.cooling) s.fitted_cooling = jobs.cooling;
        car.profile.mass_bin = -1;
        car.recent_profiles.clear();
        auto &e = report(car, "setup-fitted", tick, batch);
        e.measures = {{"wing", jobs.wing ? jobs.wing : car.spec.wing},
                      {"bias", jobs.bias ? jobs.bias : car.spec.bias},
                      {"cooling", jobs.cooling ? jobs.cooling : car.spec.cooling}};
    }
    stop.service_s = (tick - stop.started) * dt;
    stop.phase = jobs.garage ? Phase::garage : Phase::release;
    if (jobs.garage) {
        s.sport.removed = true; // Behind the garage line, clear of the shared working bay.
        report(car, "garage-in", tick, batch);
    }
    apply_condition(car);
    report(car, "pit-service-end", tick, batch).measures = {{"service_s", stop.service_s},
                                                            {"fuel_added_kg", jobs.fuel}};
}
double reference_time(const Track &track, const Vehicle &car) {
    // Counterfactual green-line transit over the bypassed circuit arc.
    const auto &p = car.profile;
    double len = track.ribbon(Road::circuit).length();
    double span = std::fmod(track.exit() - track.entry() + len, len);
    double time = 0.;
    for (double d = 0; d < span; d += p.step) {
        auto i = static_cast<size_t>(std::fmod(track.entry() + d, len) / p.step) % p.speed.size();
        time += std::min(p.step, span - d) / std::max(1., p.speed[i]);
    }
    return time;
}
Control steer_to(const Track &track, const Vehicle &car, double d, double speed, double look) {
    const auto &s = car.state;
    auto ahead = track.advance(s.cursor, look, s.stop.phase == Phase::requested);
    auto goal = track.ribbon(ahead.road).frame(ahead.s, d);
    auto centre = car.frame.point;
    double yaw = pose(car.frame, s.heading).yaw;
    double dx = goal.point.x - centre.x, dy = goal.point.y - centre.y;
    double k = 2 * (-dx * std::sin(yaw) + dy * std::cos(yaw)) / std::max(1., dx * dx + dy * dy);
    Control out;
    out.steer = std::clamp(std::atan(car.spec.wheelbase * k), -.60, .60);
    speed = std::min(speed, std::sqrt(4. / std::max(.001, std::abs(k))));
    double downhill = std::max(0., -car.frame.grade) * gravity *
                      (car.spec.dry_mass + car.spec.driver_mass + s.fuel);
    double gravity_brake = downhill * car.spec.radius / car.spec.brake_nm;
    out.brake = unit((s.v - speed) * .48 + gravity_brake);
    out.throttle = unit((speed - s.v) * .40);
    out.push = car.spec.kart && speed > 1. && s.v < 2.4;
    out.deploy = 0;
    out.drs = false;
    return out;
}
} // namespace
double race_station(const Track &track, Cursor p) {
    if (p.road == Road::circuit)
        return p.s;
    double length = track.ribbon(Road::pit).length();
    if (track.entry() <= track.exit())
        return std::lerp(track.entry(), track.exit(), p.s / length);
    if (p.s < track.pit_timing())
        return std::lerp(track.entry(), track.ribbon(Road::circuit).length(),
                         p.s / track.pit_timing());
    return track.exit() * (p.s - track.pit_timing()) / (length - track.pit_timing());
}
void emergency_service(Vehicle &car, const std::vector<Vehicle> &field, double water,
                       bool weather_stops, std::int64_t tick, Batch &batch) {
    auto &s = car.state;
    const auto &cfg = car.spec.service;
    if (!s.command.automatic || s.retired || !cfg.allowed || s.stop.phase != Phase::track)
        return;
    ServiceRequest req;
    for (int i = 0; i < slot_count; ++i) {
        const auto &p = s.parts[i];
        if (i != tyre_set && p.failed && p.wear < 1.)
            req.repair = true;
    }
    auto capacity = [&](const Compound &set) {
        double demand = water * car.spec.width * .14 * std::max(28., s.v);
        return set.grip / (1 + .22 * water + .65 * demand / (1. + car.spec.water_flow * set.drain));
    };
    if (!cfg.sets.empty() && (s.parts[tyre_set].failed || weather_stops)) {
        // A marginal local shower does not justify giving up a serviceable set.
        double best = s.parts[tyre_set].failed
                          ? -1.
                          : capacity(cfg.sets[s.stop.mounted]) * (water < .12 ? 1.06 : 1.15);
        for (size_t i = 0; i < cfg.sets.size(); ++i) {
            if (int(i) == s.stop.mounted ||
                (!s.parts[tyre_set].failed && cfg.sets[i].drain == cfg.sets[s.stop.mounted].drain))
                continue;
            const auto &wheels =
                s.removed.contains(int(i)) ? s.removed.at(int(i)) : cfg.sets[i].wheels;
            if (std::any_of(wheels.begin(), wheels.end(),
                            [](auto &t) { return t.punctured || t.wear >= 1.; }))
                continue;
            bool available = true;
            for (const auto &v : field)
                if (&v != &car) {
                    int other = set_index(v.spec.service, cfg.sets[i].serial);
                    if (other >= 0 &&
                        (other == v.state.stop.mounted || v.state.removed.contains(other) ||
                         v.state.stop.jobs.tyres == cfg.sets[i].serial))
                        available = false;
                }
            double grip = capacity(cfg.sets[i]);
            if (available && grip > best) {
                req.tyres = cfg.sets[i].serial;
                best = grip;
            }
        }
    }
    if (req.repair || !req.tyres.empty()) {
        req.box = true;
        request_stop(car, req, tick, batch, field);
    }
}
void validate_jobs(const Vehicle &car, const ServiceRequest &req) {
    const auto &cfg = car.spec.service;
    require(std::isfinite(req.fuel) && req.fuel >= 0, "invalid fuel quantity");
    require(!req.garage || (cfg.garage_access && req.box), "garage closed");
    if (req.wing || req.bias || req.cooling) {
        require(req.box && cfg.setup_work && !car.spec.kart, "setup work outside practice");
        require((req.cooling == 0 || (req.cooling >= .78 && req.cooling <= 1.20)) &&
                (req.wing == 0 || (req.wing >= .88 && req.wing <= 1.14)) &&
                (req.bias == 0 || (req.bias >= .48 && req.bias <= .68)), "invalid setup request");
    }
    if (!req.box) {
        require(!req.repair && req.fuel == 0 && req.driver.empty() && req.tyres.empty(),
                "service requires a pit request");
        return;
    }
    require(cfg.allowed, "pit service unavailable under session regulations");
    require(req.fuel == 0 || (cfg.fuel_rate > 0 && req.fuel <= cfg.tank),
            "refuelling forbidden or exceeds capacity");
    require(req.tyres.empty() || set_index(cfg, req.tyres) >= 0,
            "unavailable replacement tyre serial");
    require(req.driver.empty() || (cfg.handover > 0 && driver_index(cfg, req.driver) >= 0),
            "ineligible driver change");
}
void request_stop(Vehicle &car, const ServiceRequest &req, std::int64_t tick, Batch &batch,
                  const std::vector<Vehicle> &field) {
    if (!req.box)
        return;
    auto &s = car.state;
    const auto &cfg = car.spec.service;
    auto &stop = s.stop;
    std::string reason;
    if (s.retired || stop.phase != Phase::track)
        reason = "entry-unavailable";
    else if (req.fuel > 0 && s.fuel + req.fuel > cfg.tank)
        reason = "insufficient-tank-space";
    else if (!req.driver.empty() && req.driver == car.spec.driver.id)
        reason = "driver-already-mounted";
    else if (!req.tyres.empty())
        for (const auto &v : field) {
            const auto &other = v.state.stop;
            int idx = set_index(v.spec.service, req.tyres);
            if (idx >= 0 &&
                (idx == other.mounted || (&v != &car && v.state.removed.contains(idx)) ||
                 (other.phase != Phase::track && other.jobs.tyres == req.tyres)))
                reason = "tyre-set-unavailable";
        }
    if (!req.tyres.empty() && reason.empty()) {
        int idx = set_index(cfg, req.tyres);
        const auto &wheels = s.removed.contains(idx) ? s.removed.at(idx) : cfg.sets[idx].wheels;
        if (std::any_of(wheels.begin(), wheels.end(),
                        [](auto &w) { return w.punctured || w.wear >= 1.; }))
            reason = "unserviceable-tyres";
    }
    if (!reason.empty()) {
        report(car, "pit-request-rejected", tick, batch, reason);
        return;
    }
    stop.phase = Phase::requested;
    stop.jobs = req;
    stop.fuel_added = 0;
    stop.queue_s = 0;
    stop.service_s = 0;
    stop.ready = tick + std::ceil((4. + (req.tyres.empty() ? 0. : 4.) + (req.repair ? 3. : 0.)) *
                                  (1.5 - cfg.cohesion * .5) / dt);
    stop.waiting = false;
    stop.unsafe = false;
    report(car, "pit-request", tick, batch);
}
Control pit_control(const Track &track, Vehicle &car, const std::vector<Vehicle> &field,
                    Control input, std::int64_t tick, Batch &batch) {
    auto &s = car.state;
    auto &stop = s.stop;
    auto &cfg = car.spec.service;
    Control hold;
    hold.brake = 1;
    hold.deploy = 0;
    hold.drs = false;
    if (s.retired) {
        hold.ignition = false;
        return hold;
    }
    if (s.sport.flag == 6) {
        // Move absolute work deadlines together; partially transferred fuel and
        // completed work stay intact. The stationary penalty clock also pauses.
        if (stop.ready > tick)
            ++stop.ready;
        if (stop.phase == Phase::working) {
            ++stop.started;
            ++stop.end;
            ++stop.driver_at;
            ++stop.wheels_at;
            ++stop.repair_at;
            ++stop.fuel_from;
            ++stop.fuel_until;
        }
        if (s.sport.hold_until)
            ++s.sport.hold_until;
        hold.ignition = false;
        return hold;
    }
    if (stop.phase == Phase::outbound && tick < stop.ready) {
        hold.ignition = false;
        return hold;
    }
    if (s.sport.hold_until && !s.sport.hold_complete &&
        (s.v >= .45 || std::abs(s.d - cfg.offset) >= car.spec.width * .6 ||
         std::abs(s.cursor.s - cfg.bay) > car.spec.length * .5))
        s.sport.hold_until = 0;
    if (stop.phase == Phase::track)
        return input;
    double len = track.ribbon(Road::circuit).length();
    if (stop.phase == Phase::requested) {
        double left = std::fmod(track.entry() - s.cursor.s + len, len);
        if (left > std::max(80., s.v * s.v / 8.))
            return input;
        return steer_to(track, car, 0,
                        std::sqrt(cfg.limit * cfg.limit +
                                  6 * std::max(0., left - .5 * car.spec.length - .3 * s.v)),
                        std::clamp(s.v * .45, 6., 20.));
    }
    if (stop.phase == Phase::working) {
        work(car, tick, batch);
        if (stop.phase == Phase::working) {
            hold.ignition = false;
            return hold;
        }
    }
    if (stop.phase == Phase::garage) return hold;
    if (stop.phase == Phase::release) {
        // Check the approaching fast lane over the time required to clear the bay.
        for (const auto &v : field) {
            if (&v == &car || v.state.sport.removed || v.state.cursor.road != Road::pit ||
                v.state.stop.phase == Phase::working || v.state.stop.phase == Phase::release)
                continue;
            double gap = s.cursor.s - v.state.cursor.s;
            double clearance = (car.spec.length + v.spec.length) * .5;
            if (std::abs(v.state.d - cfg.offset) < car.spec.width * .6 && gap > clearance)
                continue;
            // A stopped neighbour can remain alongside while we pull straight
            // ahead in the service lane. Yield to moving traffic entering it.
            if (v.state.v < .5 &&
                (gap > 0. || std::abs(v.state.d - s.d) > (car.spec.width + v.spec.width) * .5))
                continue;
            if (gap >= -clearance && gap < clearance + 1.6 * v.state.v) {
                if (!stop.unsafe)
                    report(car, "unsafe-release-held", tick, batch, v.spec.id);
                stop.unsafe = true;
                return hold;
            }
        }
        stop.phase = Phase::outbound;
        stop.unsafe = false;
        report(car, "pit-release", tick, batch);
    }
    double look = std::clamp(3. + s.v * .38, 4., 13.);
    double speed = cfg.limit, target = 0.;
    if (stop.phase == Phase::inbound) {
        double bay_left = std::max(0., cfg.bay - s.cursor.s);
        speed = std::min({speed, std::sqrt(5. * bay_left), bay_left * 1.25});
        double dest = cfg.bay;
        target = cfg.offset * unit((45. - (cfg.bay - s.cursor.s - look)) / 30.);
        bool occupied = false;
        double leader_speed = 0.;
        for (const auto &v : field) {
            if (&v == &car || v.state.sport.removed || v.state.cursor.road != Road::pit)
                continue;
            double gap = v.state.cursor.s - s.cursor.s;
            if (gap <= 0)
                continue;
            bool shared = cfg.bay == v.spec.service.bay && v.state.stop.phase != Phase::outbound;
            if (!shared && std::abs(v.state.d - s.d) > (car.spec.width + v.spec.width) * .5 + .25)
                continue;
            double clearance = (car.spec.length + v.spec.length) * .5 + 1.8;
            double bound = v.state.cursor.s - clearance;
            if (bound < dest) {
                dest = bound;
                leader_speed = v.state.v;
                occupied = shared;
            }
        }
        double left = dest - s.cursor.s;
        speed = std::min({speed, std::sqrt(leader_speed * leader_speed + 5. * std::max(0., left)),
                          leader_speed + left * 1.25});
        if (occupied && cfg.bay - s.cursor.s < 4 * car.spec.length && left < 2. && s.v < 1.) {
            if (!stop.waiting)
                report(car, "pit-queue", tick, batch);
            stop.waiting = true;
            stop.queue_s += dt;
        } else if (!occupied && s.v < .45 &&
                   ((std::abs(cfg.bay - s.cursor.s) < .35 && std::abs(s.d - cfg.offset) < .9) ||
                    (s.cursor.s > cfg.bay && s.cursor.s - cfg.bay < car.spec.length * .5 &&
                     std::abs(s.d - cfg.offset) < car.spec.width * .6))) {
            // A shunt can push a stopped car past the marks. The bay crew
            // can still reach it while its footprint straddles the work area.
            if (tick >= stop.ready)
                start_work(car, tick, batch);
            return hold;
        }
    }
    if (stop.phase == Phase::outbound) {
        double to_line = car.merge_pit - .5 * car.spec.length - s.cursor.s;
        double to_join = track.ribbon(Road::pit).length() - s.cursor.s;
        const auto &circuit = track.ribbon(Road::circuit);
        std::array<double, 3> projected{};
        if (to_line < 0.)
            projected = circuit.project(car.frame.point);
        for (const auto &v : field) {
            if (&v == &car || v.state.sport.removed)
                continue;
            const auto &other = v.state;
            double clearance = (car.spec.length + v.spec.length) * .5 + 1.;
            if (other.cursor.road == Road::pit) {
                double gap = other.cursor.s - s.cursor.s;
                bool in_lane =
                    other.stop.phase == Phase::outbound ||
                    std::abs(other.d - target) < (car.spec.width + v.spec.width) * .5 + .2;
                if (gap > 0 && in_lane) {
                    // Reserve reaction distance even at equal speeds: the car ahead
                    // may brake for a tight exit turn or the give-way line.
                    double room = gap - clearance;
                    speed = std::min({speed, std::sqrt(other.v * other.v + 4. * std::max(0., room)),
                                      std::max(0., room / .85)});
                }
            } else if (to_line >= 0. && to_line < std::max(12., s.v * s.v / 4. + clearance)) {
                double gap = std::remainder(car.merge_main - other.cursor.s, len);
                double approach = to_line / std::max(3., s.v);
                double relative = std::max(0., other.v - cfg.limit);
                double shared_time = (to_join - to_line) / cfg.limit;
                // Include acceleration from rest, time on shared pavement under
                // the limiter and the faster car's reaction time at the junction.
                double clear_gap = clearance + 1.5 * other.v + relative * shared_time +
                                   std::max(0., cfg.limit - s.v) * other.v / 3.;
                if (gap >= -clearance && gap - approach * other.v < clear_gap) {
                    speed = std::min({speed, std::sqrt(4. * to_line), 1.15 * to_line});
                    if (!stop.unsafe)
                        report(car, "pit-merge-held", tick, batch, v.spec.id);
                    stop.unsafe = true;
                }
            } else if (to_line < 0.) {
                double gap = std::remainder(other.cursor.s - projected[0], len);
                if (gap > 0. &&
                    std::abs(other.d - projected[1]) < (car.spec.width + v.spec.width) * .5 + .4)
                    speed = std::min(
                        {speed, std::sqrt(other.v * other.v + 5. * std::max(0., gap - clearance)),
                         other.v + std::max(0., gap - clearance)});
            }
        }
    }
    // Anticipate curvature on the open ribbon including sharp entry/exit turns.
    const auto &road = track.ribbon(Road::pit);
    for (double ahead : {0., look, 2 * look}) {
        auto f = road.frame(std::min(road.length(), s.cursor.s + ahead));
        speed = std::min(speed, std::sqrt(3.8 / std::max(.001, std::abs(f.curvature)) + 5 * ahead));
    }
    return steer_to(track, car, target, speed, look);
}
void cancel_retired_stop(State &s, std::int64_t tick) {
    auto &stop = s.stop;
    if (stop.phase == Phase::working)
        stop.service_s = (std::min(tick, stop.end) - stop.started) * dt;
    stop.phase = s.cursor.road == Road::pit ? Phase::stranded : Phase::track;
    stop.jobs = {};
    stop.fuel_added = 0.;
}
void pit_progress(const Track &track, Vehicle &car, Cursor from, std::int64_t tick, Batch &batch) {
    auto &s = car.state;
    auto &stop = s.stop;
    if (s.retired)
        return;
    double length = track.ribbon(Road::circuit).length();
    auto passage = [&](double before, double after) {
        return (tick - 1 + before / std::max(1e-12, before + after)) * dt;
    };
    if (s.cursor.road == from.road) {
        if (from.road == Road::circuit) {
            double moved = s.cursor.s - from.s + (s.cursor.lap - from.lap) * length;
            if (moved > 0 && s.command.flag == 0 && !s.contacted && !s.retired &&
                s.mind.formation_done) {
                auto crossing = [&](double gate) {
                    double ahead = gate - from.s;
                    if (ahead <= 0)
                        ahead += length;
                    return ahead <= moved ? passage(ahead, moved - ahead) : -1.;
                };
                double begin = crossing(track.entry()), end = crossing(track.exit());
                if (begin >= 0)
                    stop.clean_entry = begin;
                if (end >= 0 && stop.clean_entry >= 0) {
                    stop.clean_transit = end - stop.clean_entry;
                    stop.clean_entry = -1.;
                }
            } else
                stop.clean_entry = -1.;
        }
        return;
    }
    if (s.cursor.road == Road::pit) {
        stop.entered = tick;
        stop.phase =
            s.sport.service_kind == Remedy::drive_through ? Phase::outbound : Phase::inbound;
        bool neutral = s.sport.flag == 4 || s.sport.flag == 5 || s.sport.flag == 6;
        if (neutral && (s.sport.service_kind == Remedy::drive_through ||
                        s.sport.service_kind == Remedy::stop_go)) {
            stop.phase = Phase::outbound;
            report(car, "penalty-deferred", tick, batch, "neutralised-entry").sequence =
                s.sport.serving;
            s.sport.serving = 0;
            s.sport.service_kind = Remedy::none;
            s.sport.hold_s = 0.;
        }
        double left = track.entry() - from.s;
        if (left < 0)
            left += length;
        stop.entry_time = passage(left, s.cursor.s);
        stop.clean_entry = -1.;
        stop.measured_reference = stop.clean_transit > 0.;
        stop.reference_s =
            stop.measured_reference ? stop.clean_transit : reference_time(track, car);
        if (!s.mind.target.empty())
            batch.events.push_back(
                {"attack-aborted", car.spec.id, s.mind.target, tick * dt, 0, s.completed_laps});
        s.mind.target.clear();
        s.mind.rival.clear();
        auto &entry = report(car, "pit-entry", tick, batch);
        entry.time = stop.entry_time;
        entry.measures = {{"speed_m_s", s.v}, {"speed_limit_m_s", car.spec.service.limit}};
    } else {
        double exit_time = passage(track.ribbon(Road::pit).length() - from.s,
                                   std::max(0., s.cursor.s - track.exit()));
        double elapsed = exit_time - stop.entry_time;
        auto &exit = report(car, "pit-exit", tick, batch);
        exit.time = exit_time;
        exit.cause = stop.measured_reference ? "measured-reference" : "profile-reference";
        exit.measures = {{"pit_lane_s", elapsed},
                         {"service_s", stop.service_s},
                         {"queue_s", stop.queue_s},
                         {"reference_s", stop.reference_s},
                         {"pit_loss_s", elapsed - stop.reference_s}};
        stop.phase = Phase::track;
        stop.jobs = {};
        stop.fuel_added = 0;
        s.mind.next_scan = tick;
    }
}
void validate_service(const Vehicle &car, const State &s, std::int64_t tick) {
    auto &cfg = car.spec.service;
    const auto &stop = s.stop;
    require((s.fitted_cooling == 0 || (s.fitted_cooling >= .78 && s.fitted_cooling <= 1.20)) &&
            (s.fitted_wing == 0 || (s.fitted_wing >= .88 && s.fitted_wing <= 1.14)) &&
            (s.fitted_bias == 0 || (s.fitted_bias >= .48 && s.fitted_bias <= .68)),
            "invalid fitted setup");
    auto valid_part = [](const Part &p) {
        require(p.distance >= 0 && p.distance <= 1e15 && p.wear >= 0 && p.wear <= 1 &&
                    p.damage >= 0 && p.damage <= 1 && p.temperature >= -100 &&
                    p.temperature <= 4000 && p.hazard_left >= 0 && std::isfinite(p.hazard_left),
                "invalid component condition");
    };
    for (auto &part : s.parts)
        valid_part(part);
    require(s.cursor.road == Road::pit || s.cursor.road == Road::circuit, "invalid road");
    require(stop.phase >= Phase::track && stop.phase <= Phase::garage &&
                (stop.phase != Phase::garage || (s.sport.removed && stop.jobs.garage)) &&
                (stop.phase != Phase::stranded || s.retired) &&
                (s.cursor.road == Road::pit) == (stop.phase >= Phase::inbound),
            "inconsistent pit phase");
    require(stop.driver >= 0 && size_t(stop.driver) < std::max(size_t(1), cfg.drivers.size()) &&
                stop.mounted >= 0 && size_t(stop.mounted) < std::max(size_t(1), cfg.sets.size()),
            "invalid service identity");
    require(stop.ready >= 0 && stop.ready <= 100000010000LL && stop.entered >= 0 &&
                stop.entered <= tick && stop.started >= 0 && stop.started <= tick &&
                stop.end >= stop.started && stop.end <= 100000100000LL &&
                (stop.phase != Phase::working || stop.end >= tick),
            "invalid service clock");
    for (double value : {stop.reference_s, stop.service_s, stop.queue_s})
        require(std::isfinite(value) && value >= 0, "invalid pit time");
    require(stop.crew_fatigue >= 0 && stop.crew_fatigue <= 1, "invalid crew fatigue");
    require(stop.fuel_added >= 0 && stop.fuel_added <= stop.jobs.fuel, "invalid fuel delivery");
    if (stop.phase == Phase::working) {
        for (auto deadline : {stop.driver_at, stop.wheels_at, stop.repair_at})
            require(deadline >= stop.started && deadline <= stop.end, "invalid work deadline");
        if (!stop.jobs.tyres.empty())
            require((stop.mounted == set_index(cfg, stop.jobs.tyres)) == (stop.wheels_at < tick),
                    "tyre identity disagrees with work deadline");
        if (!stop.jobs.driver.empty())
            require((stop.driver == driver_index(cfg, stop.jobs.driver)) == (stop.driver_at < tick),
                    "driver identity disagrees with handover deadline");
        if (stop.jobs.fuel > 0) {
            require(stop.fuel_from >= stop.started && stop.fuel_until > stop.fuel_from &&
                        stop.fuel_until <= stop.end,
                    "invalid fuel interval");
            double progress = std::clamp(
                double(tick - 1 - stop.fuel_from) / (stop.fuel_until - stop.fuel_from), 0., 1.);
            require(std::abs(stop.jobs.fuel * progress - stop.fuel_added) < 1e-9,
                    "fuel delivery disagrees with work clock");
        }
    }
    require(stop.entry_time >= 0 && stop.entry_time <= tick * dt && stop.clean_entry >= -1 &&
                stop.clean_entry <= tick * dt && stop.clean_transit >= -1 &&
                stop.clean_transit <= tick * dt,
            "invalid pit reference time");
    require(stop.jobs.box == (stop.phase != Phase::track && stop.phase != Phase::stranded),
            "missing service order");
    validate_jobs(car, stop.jobs);
    for (auto &[idx, part] : s.removed_parts) {
        require(idx >= 0 && size_t(idx) < cfg.sets.size() && idx != stop.mounted,
                "invalid removed set");
        valid_part(part);
    }
}
} // namespace race

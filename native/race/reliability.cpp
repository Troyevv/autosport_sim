#include "dynamics.hpp"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace race {
double service_draw(Stop &stop) {
    auto x = (stop.rng += 0x9e3779b97f4a7c15ULL);
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return (double((x ^ (x >> 31)) >> 12) + .5) * 0x1p-52;
}
namespace {
void technical(Vehicle &car, Slot slot, const char *kind, const char *cause, double time,
               Batch &batch) {
    auto &s = car.state;
    auto &p = s.parts[slot];
    Event e{kind, car.spec.id, "", time, 0, s.completed_laps};
    e.slot = slots[slot];
    e.cause = cause;
    e.measures = {{"distance_m", p.distance},
                  {"temperature_c", p.temperature},
                  {"wear", p.wear},
                  {"damage", p.damage}};
    e.driver = s.stop.driver;
    e.mounted = s.stop.mounted;
    batch.events.push_back(std::move(e));
}
bool critical(Slot slot) {
    return slot == engine || slot == transmission || slot == chassis || slot == suspension ||
           slot == brakes;
}
void fail(Vehicle &car, Slot slot, const char *cause, double time, Batch &batch) {
    auto &s = car.state;
    auto &part = s.parts[slot];
    if (part.failed)
        return;
    part.failed = part.diagnosed = true;
    part.damage = 1.;
    if (slot == tyre_set &&
        std::none_of(s.tyres.begin(), s.tyres.end(), [](auto &t) { return t.punctured; })) {
        auto weakest = std::max_element(s.tyres.begin(), s.tyres.end(), [](auto &a, auto &b) {
            return a.wear + a.flat + a.blister < b.wear + b.flat + b.blister;
        });
        weakest->punctured = true;
    }
    technical(car, slot, "component-failure", cause, time, batch);
    if (critical(slot) && !s.retired) {
        s.retired = true;
        batch.events.push_back({"retirement", car.spec.id, slots[slot], time, 0, s.completed_laps});
    }
}
} // namespace
void reserve_next_failure(State &s, Slot slot) {
    auto &part = s.parts[slot];
    // A consumed exponential threshold denotes an event, not restored life.
    // Book the next arrival at failure time; subsequent repairs never draw RNG.
    if (part.failed && part.hazard_left <= 0 && part.wear < 1 && slot != tyre_set)
        part.hazard_left = -std::log(service_draw(s.stop));
}
void init_service(Vehicle &car, const Conditions &env) {
    car.nominal = std::make_shared<const Spec>(car.spec);
    auto &s = car.state;
    car.seed = env.seed;
    s.stop.rng = env.seed;
    for (unsigned char c : car.spec.id)
        s.stop.rng = (s.stop.rng ^ c) * 1099511628211ULL;
    s.stop.crew_fatigue = car.spec.service.fatigue;
    for (int i = 0; i < slot_count; ++i) {
        auto &fit = car.spec.service.fitted[i];
        if (fit.serial.empty())
            continue;
        if (!(fit.life > 0))
            throw std::invalid_argument("invalid component service life");
        s.parts[i] = fit.initial;
        reserve_next_failure(s, static_cast<Slot>(i));
        if (s.parts[i].failed && critical(static_cast<Slot>(i)))
            s.retired = true;
        if (s.parts[i].hazard_left == 0 && !s.parts[i].failed)
            s.parts[i].hazard_left = -std::log(service_draw(s.stop));
    }
    validate_service(car, s, 0);
    apply_condition(car);
}
void apply_condition(Vehicle &car) {
    auto &p = car.spec;
    const auto &base = *car.nominal;
    p.wing = car.state.fitted_wing ? car.state.fitted_wing : base.wing;
    p.cooling = car.state.fitted_cooling ? car.state.fitted_cooling : base.cooling;
    p.bias = car.state.fitted_bias ? car.state.fitted_bias : base.bias;
    std::array<double, slot_count> integrity;
    for (int i = 0; i < slot_count; ++i) {
        const auto &part = car.state.parts[i];
        // Normal wear within the design tolerance still delivers rated output.
        int bin =
            int(100 * std::clamp(part.damage + .5 * std::max(0., 2 * part.wear - 1.), 0., 1.));
        if (bin != car.health_bins[i])
            car.profile.mass_bin = -1;
        car.health_bins[i] = bin;
        integrity[i] = 1. - bin * .01;
    }
    p.power_kw = base.power_kw * (.2 + .8 * integrity[engine]);
    p.torque_nm = base.torque_nm * (.2 + .8 * integrity[engine]);
    p.efficiency = base.efficiency * (.45 + .55 * integrity[transmission]);
    p.shift_s = base.shift_s * (2 - integrity[transmission]);
    p.brake_nm = base.brake_nm * (.15 + .85 * integrity[brakes]);
    p.spring_rate = base.spring_rate * (.25 + .75 * integrity[suspension]);
    p.radiator_kw = base.radiator_kw * (.1 + .9 * integrity[cooling]);
    p.front_area = base.front_area * integrity[chassis];
    p.wing_area = base.wing_area * integrity[wing];
    p.floor_area = base.floor_area * integrity[floor_panel];
    p.base_drag = base.base_drag * (1 + .35 * (1 - integrity[chassis])) +
                  base.wing_drag * (1 - integrity[wing]);
    if (!p.service.sets.empty()) {
        auto &set = p.service.sets[car.state.stop.mounted];
        p.compound_grip = set.grip;
        p.compound_wear = set.wear;
        p.compound_drain = set.drain;
        p.tread_mm = set.tread;
        p.low_c = base.low_c + set.shift;
        p.high_c = base.high_c + set.shift;
    }
    if (!p.service.drivers.empty() && p.driver.id != p.service.drivers[car.state.stop.driver].id)
        p.driver = p.service.drivers[car.state.stop.driver];
}
void impact_damage(Vehicle &car, Vec normal, double delta_v, double time, Batch &batch,
                   const std::string &other, const char *cause) {
    if (delta_v < 1.)
        return; // elastic compliance of the bodywork
    double yaw = pose(car.frame, car.state.heading).yaw;
    double longitudinal = normal.x * std::cos(yaw) + normal.y * std::sin(yaw);
    Slot slot = longitudinal > .50 ? chassis : longitudinal < -.50 ? wing : suspension;
    if (car.spec.service.fitted[slot].serial.empty())
        slot = chassis;
    if (car.spec.service.fitted[slot].serial.empty())
        return;
    auto &part = car.state.parts[slot];
    if (part.failed)
        return;
    // Specific absorbed kinetic energy, J/kg, above elastic compliance.
    double crush = (delta_v * delta_v - 1.) / (slot == chassis ? 340. : 170.);
    part.damage = std::min(1., part.damage + crush);
    technical(car, slot, "component-impact", cause, time, batch);
    batch.events.back().other = other;
    if (part.damage >= 1.)
        fail(car, slot, cause, time, batch);
}
void barrier_contact(Vehicle &car, const Track &track, const Frame &before, double initial_d,
                     double initial_heading, double time, Batch &batch) {
    auto &s = car.state;
    auto edge = [&](const Frame &f, double heading, double sign) {
        const auto &r = f.section;
        double reach = (std::abs(std::cos(heading)) * car.spec.width +
                        std::abs(std::sin(heading)) * car.spec.length) *
                       .5;
        return (sign > 0 ? r.left + r.kerb_left + r.runoff_left
                         : r.right + r.kerb_right + r.runoff_right) -
               reach;
    };
    double sign = s.d >= 0 ? 1. : -1.;
    double limit = edge(car.frame, s.heading, sign);
    double penetration = sign * s.d - limit;
    if (penetration <= 0 || sign * initial_d > edge(before, initial_heading, sign) + .05)
        return;
    double outward = sign * ((s.reversing ? -1. : 1.) * s.v * std::sin(s.heading) +
                             s.lateral_v * std::cos(s.heading));
    if (outward <= 0)
        return;
    Vec n{-sign * car.frame.forward.y, sign * car.frame.forward.x, 0};
    impact_damage(car, n, outward, time, batch, "barrier", "boundary-impact");
    s.d = sign * limit;
    // Inelastic normal impulse. Retain the longitudinal projection along the wall.
    s.v = std::max(0., s.v - (s.reversing ? -1. : 1.) * outward * sign * std::sin(s.heading));
    s.lateral_v -= outward * sign * std::cos(s.heading);
    s.contacted = true;
    car.frame = track.ribbon(s.cursor.road).frame(s.cursor.s, s.d);
}
void update_parts(Vehicle &car, double travel, const Conditions &env, double time, Batch &batch) {
    auto &s = car.state;
    const auto &r = car.reading;
    const auto &p = car.spec;
    double drive = r.power / std::max(1., p.power_kw);
    double bump = (car.frame.section.roughness +
                   (car.frame.section.surface(s.d) == Surface::kerb ? .04 : 0.)) *
                  s.v;
    double lateral = std::abs(s.ay) / gravity;
    for (int i = 0; i < slot_count; ++i) {
        const auto &fit = p.service.fitted[i];
        if (fit.serial.empty())
            continue;
        auto slot = static_cast<Slot>(i);
        auto &part = s.parts[i];
        double duty = 0, target = env.ambient, limit = 120.;
        switch (slot) {
        case engine:
        case cooling:
            duty = drive;
            target = s.coolant;
            limit = 110;
            break;
        case transmission:
            duty = drive + r.shift;
            target = s.coolant + drive * p.gear_heat;
            break;
        case brakes: {
            bool carbon = p.driver.category == "F1" || p.driver.category == "F2" ||
                          p.driver.category == "F3" || p.driver.category == "Hypercar";
            // Pads, rotors and bells absorb brake work. Airflow and thermal radiation
            // remove heat even while coasting; the discs exchange no wheel work at rest.
            double mass = p.dry_mass * .035;
            double capacity = mass * (carbon ? .80 : .48); // kJ/K
            double area = mass * .065;                     // exposed m² including cooling vanes
            double delta = part.temperature - env.ambient;
            double radiation =
                .8 * 5.670374419e-11 * area *
                (std::pow(part.temperature + 273.15, 4) - std::pow(env.ambient + 273.15, 4));
            double convection = area * (.014 + .0016 * s.v) * delta;
            part.temperature += dt * (r.friction_brake_kw - convection - radiation) / capacity;
            duty = r.friction_brake_kw / std::max(1., p.dry_mass * gravity * 30. / 1000.);
            limit = carbon ? 1050. : 690.;
            break;
        }
        case tyre_set: {
            double temp = 0, wear = 0;
            bool puncture = false;
            for (const auto &t : s.tyres) {
                temp += .25 * t.core;
                wear = std::max(wear, t.wear);
                puncture |= t.punctured;
            }
            part.temperature = temp;
            part.wear = wear;
            part.distance += travel;
            if (part.failed)
                continue;
            const auto &set = p.service.sets[s.stop.mounted];
            double stress = 0.;
            for (const auto &w : r.wheels)
                stress = std::max(stress, std::max(0., w.load / p.max_load - 1.));
            double heat = std::max(0., (temp - p.high_c) / 30.);
            part.hazard_left -=
                travel / fit.life * (stress * stress + heat * heat + (set.defect ? 2. : 0.));
            if (puncture || part.hazard_left <= 0) {
                fail(car, slot,
                     puncture     ? "puncture"
                     : set.defect ? "carcass-defect"
                                  : "carcass-overload",
                     time, batch);
                part.hazard_left = 0.;
            }
            continue;
        }
        default:
            duty = .25 * lateral + .4 * bump;
            target = env.ambient + 5 * duty;
        }
        if (slot != brakes)
            part.temperature += (target - part.temperature) * dt / 20.;
        double hot = std::max(0., (part.temperature - limit) / 25.);
        double exposure = travel / fit.life * (.65 + .7 * duty + hot * hot);
        part.distance += travel;
        part.wear = std::min(1., part.wear + exposure);
        if (part.failed)
            continue;
        double vulnerability = part.wear * part.wear + part.damage + hot;
        double fatigue = .01 + 8 * vulnerability * vulnerability;
        double flaw = fit.defect ? 1. + duty * duty : 0.;
        part.hazard_left -= travel / fit.life * (fatigue + flaw);
        if (part.wear >= 1 || part.hazard_left <= 0) {
            fail(car, slot,
                 part.wear >= 1     ? "life-exhausted"
                 : flaw > fatigue   ? (fit.defect == 2 ? "batch-defect" : "serial-defect")
                 : hot > 0          ? "overheat"
                 : part.damage > .1 ? "impact-fatigue"
                                    : "load-fatigue",
                 time, batch);
            part.hazard_left = std::max(0., part.hazard_left);
            reserve_next_failure(s, slot);
        } else if (!part.diagnosed && (part.damage >= .12 || hot > .3 || part.wear > .8)) {
            part.diagnosed = true;
            technical(car, slot, "component-warning",
                      part.damage >= .12 ? "vibration"
                      : hot > .3         ? "temperature"
                                         : "wear",
                      time, batch);
        }
    }
    if (!s.retired && !s.contacted && s.v == 0. && r.launch_bound_n < r.escape_resistance_n) {
        s.retired = true;
        technical(car, tyre_set, "component-immobilised", "insufficient-traction", time, batch);
        batch.events.back().measures["available_force_n"] = r.launch_bound_n;
        batch.events.back().measures["resistance_n"] = r.escape_resistance_n;
        batch.events.push_back(
            {"retirement", car.spec.id, slots[tyre_set], time, 0, s.completed_laps});
    }
}
} // namespace race

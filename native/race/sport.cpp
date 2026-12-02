#include "dynamics.hpp"
#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <set>

namespace race {
namespace {
Event &notice(Batch &batch, const Vehicle &car, const char *kind, std::int64_t tick,
              std::string cause = {}, std::string other = {}) {
    auto &e = batch.events.emplace_back(
        Event{kind, car.spec.id, std::move(other), tick * dt, 0, car.state.completed_laps});
    e.cause = std::move(cause);
    return e;
}
const char *name(Neutral phase) {
    constexpr const char *names[] = {"green", "vsc", "sc-deploy", "sc-train",
                                     "sc-in", "red", "restart"};
    return names[int(phase)];
}
const char *name(Remedy r) {
    constexpr const char *names[] = {"no-further-action", "warning",     "return-position", "time",
                                     "drive-through",     "stop-and-go", "disqualification"};
    return names[int(r)];
}
bool running(const Vehicle &c) {
    return !c.state.sport.removed && !c.state.retired && !c.state.sport.excluded && c.state.sport.finish < 0;
}
double reference(const Vehicle &c, const SportingRules &rules) {
    return std::min(rules.caution_speed,
                    std::sqrt(3.2 / std::max(.001, std::abs(c.frame.curvature))));
}
double forward(double a, double b, double length) { return std::fmod(b - a + length, length); }
} // namespace
double Dynamics::progress(const Vehicle &c) const {
    return (c.state.cursor.lap + c.grid_lap) * track_.ribbon(Road::circuit).length() +
           race_station(track_, c.state.cursor);
}
void Dynamics::direct(Batch &batch) {
    auto &rc = direction_;
    const auto &rules = env_.rules;
    const auto &road = track_.ribbon(Road::circuit);
    double len = road.length();
    auto transition = [&](Neutral mode) {
        rc.mode = mode;
        rc.resume_at = 0;
        rc.since = tick_;
        notice(batch, cars_.front(), "flag", tick_,
               mode == Neutral::virtual_car && rules.full_course_yellow ? "full-course-yellow"
                                                                        : name(mode));
        for (auto &c : cars_) {
            c.state.sport.delta = 0;
            c.state.sport.delta_fast = false;
            c.state.sport.had_delta = false;
        }
    };
    for (auto &h : rc.hazards) {
        auto it = std::find_if(cars_.begin(), cars_.end(),
                               [&](const auto &c) { return c.spec.id == h.entry; });
        if (h.recovery) {
            h.station = race_station(track_, it->state.cursor);
            h.offset = it->state.d;
            h.obstructs = it->state.cursor.road == Road::circuit &&
                          h.offset <= it->frame.section.left &&
                          h.offset >= -it->frame.section.right;
        }
        if (h.cleared_at != tick_)
            continue;
        if (h.recovery && it->state.v > 1.) {
            h.cleared_at += 50;
            continue;
        }
        if (h.recovery) {
            it->state.sport.removed = true;
            it->state.v = it->state.lateral_v = 0.;
        }
        notice(batch, *it, h.recovery ? "vehicle-recovered" : "debris-cleared", tick_).measures = {
            {"station_m", h.station}};
    }
    std::erase_if(rc.hazards, [&](const Hazard &h) { return h.cleared_at <= tick_; });
    int blocked = 0;
    bool response_due = false;
    for (const auto &h : rc.hazards) {
        if (h.recovery && h.obstructs && h.cleared_at - tick_ < 1480)
            ++blocked;
        response_due |= h.obstructs && h.cleared_at - tick_ < (h.recovery ? 1480 : 380);
    }
    bool impassable = false;
    for (size_t i = 0; i < rc.hazards.size(); ++i) {
        const auto &a = rc.hazards[i];
        if (!a.recovery || !a.obstructs)
            continue;
        for (size_t j = 0; j < i; ++j) {
            const auto &b = rc.hazards[j];
            if (b.recovery && b.obstructs &&
                std::abs(std::remainder(a.station - b.station, len)) < 14.) {
                auto f = road.frame(a.station);
                double clear = std::max({f.section.left - std::max(a.offset, b.offset) - 1.,
                                         f.section.right + std::min(a.offset, b.offset) - 1.,
                                         std::abs(a.offset - b.offset) - 2.});
                impassable |= clear < 3.5;
            }
        }
    }
    // Standing water at a marshal post is an independent ground for suspension.
    if (tick_ % 50 == 0)
        rc.flooded = pavement_.flooded();
    bool flooded = rc.flooded;
    bool was_sc =
        rc.mode == Neutral::deploying || rc.mode == Neutral::train || rc.mode == Neutral::returning;
    if ((impassable || flooded) && rc.mode != Neutral::red && !rc.ended_under_red &&
        std::any_of(cars_.begin(), cars_.end(), running)) {
        if (rc.mode != Neutral::restarting) {
            rc.rolling_restart = rules.sc && (was_sc || rules.full_course_yellow);
            rc.restart_order.clear();
            std::vector<const Vehicle *> field;
            for (auto &c : cars_) {
                if (!running(c))
                    continue;
                c.state.sport.suspended_progress = progress(c);
                field.push_back(&c);
                if (c.state.cursor.road == Road::pit)
                    c.state.v = c.state.lateral_v = 0.;
            }
            std::stable_sort(field.begin(), field.end(),
                             [&](auto a, auto b) { return progress(*a) > progress(*b); });
            rc.countback_before = -1.;
            if (rc.chequered < 0 && rules.previous_lap_countback && !field.empty() &&
                !field.front()->state.sport.passages.empty())
                rc.countback_before = field.front()->state.sport.passages.back()[1];
            for (auto c : field)
                rc.restart_order.push_back(c->spec.id);
        }
        rc.speed = 0;
        rc.gathered = false;
        transition(Neutral::red);
    }
    if (rc.mode == Neutral::red) {
        bool stopped = std::all_of(cars_.begin(), cars_.end(),
                                   [](const auto &c) { return !running(c) || c.state.v < .5; });
        bool time_limit =
            rc.chequered >= 0 ||
            (rules.max_suspension_s > 0 && (tick_ - rc.since) * dt >= rules.max_suspension_s) ||
            (rules.max_elapsed_s > 0 && tick_ * dt >= rules.max_elapsed_s) ||
            (!rules.suspend_clock && rules.duration_s > 0 &&
             race_clock(tick_ * dt) >= rules.duration_s);
        if (!rc.ended_under_red && stopped && time_limit) {
            rc.ended_under_red = true;
            if (rc.chequered < 0)
                rc.chequered = tick_ * dt;
            for (auto &c : cars_) {
                auto &s = c.state;
                if (s.sport.excluded || s.sport.finish >= 0)
                    continue;
                // Last completed timing passage before suspension is the countback.
                s.sport.finish = std::max(0., s.last_gate - s.sport.lap_suspension_s);
                s.sport.finish_laps = s.completed_laps;
                if (rc.countback_before >= 0 && !s.sport.passages.empty()) {
                    s.sport.finish = 0.;
                    s.sport.finish_laps = 0;
                    for (const auto &gate : s.sport.passages)
                        if (gate[1] < rc.countback_before) {
                            s.sport.finish_laps = std::int64_t(gate[0]);
                            s.sport.finish = gate[2];
                        }
                }
                auto &signal = notice(batch, c, "chequered", tick_, "red-countback");
                signal.lap = s.sport.finish_laps;
                signal.measures = {{"finish_s", s.sport.finish},
                                   {"countback_before_s", rc.countback_before}};
            }
        } else if (!rc.ended_under_red && !impassable && !flooded && rc.hazards.empty() &&
                   tick_ - rc.since >= 100 && stopped) {
            // Marshals assemble the restart grid during the stoppage. This placement
            // is not driven distance and never crosses a timing gate or repairs a car.
            double behind_line = 4.;
            for (const auto &id : rc.restart_order) {
                auto &c = *std::lower_bound(
                    cars_.begin(), cars_.end(), id,
                    [](const auto &v, const auto &key) { return v.spec.id < key; });
                auto &s = c.state;
                if (!running(c))
                    continue;
                s.sport.pit_restart_hold = s.cursor.road == Road::pit;
                s.sport.awaiting_pit_exit = !s.sport.pit_restart_hold;
                s.cursor.lap = s.completed_laps + 1 - c.grid_lap;
                if (!s.sport.pit_restart_hold) {
                    behind_line += c.spec.length * .5;
                    s.cursor.s = len - behind_line;
                    behind_line += c.spec.length * .5 + 3.;
                    s.d = s.heading = 0.;
                    c.frame = road.frame(s.cursor.s);
                }
                s.v = s.lateral_v = s.ax = s.ay = 0.;
                s.reversing = false;
                s.mind.jam = false;
                s.mind.target.clear();
                s.mind.next_scan = tick_;
                s.sport.outside = false;
                s.sport.timing_gate = -1;
                s.sport.previous = s.sport.recent = {};
                s.last_gate_index = s.cursor.lap;
                std::fill(s.split_times.begin(), s.split_times.end(), -1.);
                std::fill(s.eligible.begin(), s.eligible.end(), 0);
                std::fill(s.detection_time.begin(), s.detection_time.end(), -10.);
            }
            rc.safety_car = rc.rolling_restart
                                ? Cursor{Road::circuit, 0, 0}
                                : Cursor{Road::pit, .92 * track_.ribbon(Road::pit).length(), 0};
            transition(Neutral::restarting);
        }
    } else if (rc.mode == Neutral::restarting && tick_ - rc.since >= 150) {
        for (auto &c : cars_)
            if (running(c))
                c.state.last_gate = -1.; // first crossing starts the new timed lap
        transition(rc.rolling_restart ? Neutral::train : Neutral::green);
    } else if (blocked && rules.sc &&
               (rc.mode == Neutral::green || rc.mode == Neutral::virtual_car ||
                rc.mode == Neutral::returning)) {
        transition(rc.safety_car.road == Road::pit ? Neutral::deploying : Neutral::train);
        rc.gathered = false;
    } else if (rc.mode == Neutral::green && rules.vsc && response_due) {
        transition(Neutral::virtual_car);
    } else if (rc.mode == Neutral::virtual_car && rc.hazards.empty()) {
        if (!rc.resume_at) {
            rc.resume_at = tick_ + (rules.full_course_yellow ? 150 : 600);
            notice(batch, cars_.front(), "flag", tick_,
                   rules.full_course_yellow ? "fcy-ending" : "vsc-ending");
        } else if (tick_ >= rc.resume_at)
            transition(Neutral::green);
    } else if (!rc.hazards.empty())
        rc.resume_at = 0;

    if (rc.mode == Neutral::red || rc.mode == Neutral::restarting)
        rc.suspended_s += dt;
    bool tail_clear = std::none_of(cars_.begin(), cars_.end(), [](const auto &c) {
        return running(c) && c.state.sport.awaiting_pit_exit &&
               c.state.cursor.road == Road::circuit;
    });
    if (tail_clear && rc.mode != Neutral::red && rc.mode != Neutral::restarting)
        for (auto &c : cars_)
            c.state.sport.pit_restart_hold = false;
    bool sc =
        rc.mode == Neutral::deploying || rc.mode == Neutral::train || rc.mode == Neutral::returning;
    rc.train.clear();
    std::vector<const Vehicle *> order;
    if (sc) {
        for (auto &c : cars_)
            if (running(c) && c.state.cursor.road == Road::circuit)
                order.push_back(&c);
        std::stable_sort(order.begin(), order.end(),
                         [&](auto a, auto b) { return progress(*a) > progress(*b); });
        if (rc.safety_car.road == Road::circuit)
            std::stable_sort(order.begin(), order.end(), [&](auto a, auto b) {
                return forward(a->state.cursor.s, rc.safety_car.s, len) <
                       forward(b->state.cursor.s, rc.safety_car.s, len);
            });
        for (auto c : order)
            rc.train.push_back(c->spec.id);
        if (rc.mode == Neutral::deploying) {
            double left = track_.ribbon(Road::pit).length() - .5 - rc.safety_car.s;
            double target = std::min(12., std::sqrt(6. * std::max(0., left)));
            rc.speed += std::clamp(target - rc.speed, -4. * dt, 2.4 * dt);
            rc.safety_car.s += std::clamp(rc.speed * dt, 0., std::max(0., left));
            if (left < .05) {
                rc.speed = 0;
                double gap = order.empty()
                                 ? 100.
                                 : forward(order.front()->state.cursor.s, track_.exit(), len);
                double v = order.empty() ? 20. : order.front()->state.v;
                if (order.empty() || (gap > std::max(8., v * 1.6) && gap < std::max(100., v * 9.)))
                    transition(Neutral::train);
            }
        }
        if (rc.mode == Neutral::train || rc.mode == Neutral::returning) {
            auto f = track_.ribbon(rc.safety_car.road).frame(rc.safety_car.s);
            double target = std::min(rules.caution_speed * .72,
                                     std::sqrt(2.8 / std::max(.001, std::abs(f.curvature))));
            rc.speed += std::clamp(target - rc.speed, -4. * dt, 2.4 * dt);
            rc.safety_car =
                track_.advance(rc.safety_car, rc.speed * dt, rc.mode == Neutral::returning);
            bool joined = rc.safety_car.road == Road::circuit && !order.empty();
            double station = rc.safety_car.s;
            for (auto c : order) {
                joined &=
                    forward(c->state.cursor.s, station, len) < std::max(35., c->spec.length * 9.);
                station = c->state.cursor.s;
            }
            if (joined && !rc.gathered) {
                rc.gathered = true;
                notice(batch, cars_.front(), "sc-gathered", tick_).measures = {
                    {"entries", double(order.size())}};
            }
            if (rc.mode == Neutral::train && joined && rc.hazards.empty())
                transition(Neutral::returning);
            if (rc.mode == Neutral::returning && rc.safety_car.road == Road::pit)
                transition(Neutral::green);
        }
    }
    if (!sc && rc.mode != Neutral::red && rc.mode != Neutral::restarting &&
        rc.safety_car.road == Road::pit) {
        double left = .92 * track_.ribbon(Road::pit).length() - rc.safety_car.s;
        double target = std::min(12., std::sqrt(6. * std::max(0., left)));
        rc.speed += std::clamp(target - rc.speed, -4. * dt, 2.4 * dt);
        rc.safety_car.s += std::clamp(rc.speed * dt, 0., std::max(0., left));
        if (left < .05)
            rc.speed = 0.;
    }
    for (auto &c : cars_) {
        auto &s = c.state;
        s.sport.start_progress = progress(c);
        if (tick_ % 25 == 0) {
            s.sport.previous = s.sport.recent;
            s.sport.recent = {tick_,
                              progress(c),
                              s.d,
                              s.v,
                              s.cursor.road == Road::circuit,
                              s.heading,
                              s.lateral_v,
                              s.mind.last_brake,
                              s.contacted || s.parts[brakes].failed || s.retired};
        }
        int flag = 0;
        if (s.sport.excluded)
            flag = 7;
        else if (rc.mode == Neutral::red || rc.mode == Neutral::restarting)
            flag = 6;
        else if (rc.mode == Neutral::virtual_car)
            flag = 4;
        else if (sc && rc.mode != Neutral::green)
            flag = 5;
        else if (s.cursor.road == Road::circuit) {
            for (const auto &h : rc.hazards)
                if (forward(s.cursor.s, h.station + 8, len) < std::max(100., 5 * s.v))
                    flag = std::max(flag, h.obstructs ? 2 : 1);
            if (!flag && running(c))
                for (const auto &v : cars_) {
                    if (&v == &c || !running(v) || v.state.cursor.road != Road::circuit)
                        continue;
                    double gap = forward(v.state.cursor.s, s.cursor.s, len);
                    if (progress(v) - progress(c) > len * .8 && gap < 60 && v.state.v > s.v + 1.) {
                        flag = 3;
                        break;
                    }
                }
        }
        if (s.sport.flag == 6 && flag != 6 && running(c) && s.cursor.road == Road::circuit) {
            auto &m = s.mind;
            m.rolling = rc.rolling_restart;
            m.started = false;
            m.green_tick = tick_;
            m.release_tick = tick_ + std::int64_t(4 + 14 * (1. - c.spec.driver.launch));
            m.roll_speed = s.v;
            notice(batch, c, "restart-signal", tick_, m.rolling ? "rolling" : "standing");
        }
        if (flag != s.sport.flag) {
            constexpr const char *flags[] = {"green", "yellow",     "double-yellow", "blue",
                                             "vsc",   "safety-car", "red",           "black"};
            notice(batch, c, "entry-flag", tick_, flags[flag]);
            s.mind.next_scan = tick_;
        }
        s.sport.flag = flag;
    }
}
void Dynamics::obey(Vehicle &car, Control &input) const {
    auto &s = car.state;
    auto &sp = s.sport;
    double target = 200.;
    if (sp.flag == 6 || sp.excluded)
        target = 0.;
    else if (sp.pit_restart_hold && s.stop.phase == Phase::outbound)
        target = std::sqrt(5. * std::max(0., car.merge_pit - s.cursor.s - car.spec.length));
    else if (sp.finish >= 0)
        target = env_.rules.caution_speed;
    else if (!s.command.automatic || s.cursor.road == Road::pit)
        return;
    else if (sp.flag == 4)
        target = env_.rules.full_course_yellow
                     ? env_.rules.caution_speed - .25
                     : reference(car, env_.rules) * std::clamp(1. + sp.delta * .3, .35, 1.08);
    else if (sp.flag == 1 || sp.flag == 2)
        target = reference(car, env_.rules) * (sp.flag == 2 ? .65 : 1.);
    else if (sp.flag == 3)
        target = std::max(5., s.v - .3);
    else if (sp.flag == 5) {
        target = env_.rules.caution_speed * 1.35;
        const auto &rc = direction_;
        auto pos = std::find(rc.train.begin(), rc.train.end(), car.spec.id);
        if (pos != rc.train.end()) {
            double lead_s = rc.safety_car.s, lead_v = rc.speed;
            bool following = rc.safety_car.road == Road::circuit;
            if (pos != rc.train.begin()) {
                auto leader =
                    std::lower_bound(cars_.begin(), cars_.end(), *(pos - 1),
                                     [](const auto &c, const auto &id) { return c.spec.id < id; });
                lead_s = leader->state.cursor.s;
                lead_v = leader->state.v;
                following = true;
            }
            if (following) {
                double gap = forward(s.cursor.s, lead_s, track_.ribbon(Road::circuit).length());
                target =
                    std::min(target, std::max(0., lead_v + .55 * (gap - car.spec.length - 5.)));
            }
        }
    }
    for (auto idx : open_cases_) {
        const auto &k = direction_.cases[idx];
        if (k.entry == car.spec.id && k.remedy == Remedy::give_back && k.status == Verdict::ordered)
            target = std::min(target, std::max(3., s.v - 2.));
    }
    if (s.v + .15 >= target) {
        input.throttle = 0;
        input.deploy = 0;
        input.push = false;
        input.brake = std::max(input.brake,
                               std::clamp((s.v - target) * .4 + (target == 0 ? .5 : 0.), 0., 1.));
    }
}
void Dynamics::investigate(const Vehicle &car, std::string other, std::string reason,
                           std::map<std::string, double> evidence, Batch &batch) {
    auto &cases = direction_.cases;
    if (reason.ends_with("-contact"))
        for (auto idx : open_cases_) {
            const auto &prior = cases[idx];
            if (prior.status == Verdict::investigating && prior.entry == car.spec.id &&
                prior.other == other && prior.reason == reason)
                return;
        }
    open_cases_.push_back(cases.size());
    auto &k = cases.emplace_back(Case{int(cases.size() + 1), car.spec.id, std::move(other),
                                      std::move(reason), std::move(evidence), tick_ + 1});
    auto &e = notice(batch, car, "investigation", k.opened, k.reason, k.other);
    e.sequence = k.id;
    e.measures = k.evidence;
}
void Dynamics::decide_cases(Batch &batch) {
    const auto &rules = env_.rules;
    for (auto idx : open_cases_) {
        auto &k = direction_.cases[idx];
        if (k.status != Verdict::investigating && k.status != Verdict::ordered && !k.review_pending)
            continue;
        auto &c = *std::lower_bound(cars_.begin(), cars_.end(), k.entry,
                                    [](const auto &v, const auto &id) { return v.spec.id < id; });
        auto &s = c.state;
        auto &sp = s.sport;
        auto decision = [&](const char *kind) {
            auto &e = notice(batch, c, kind, tick_ + 1, name(k.remedy), k.other);
            e.sequence = k.id;
            e.measures = {{"case", double(k.id)}, {"due_lap", double(k.due_lap)}};
        };
        if (k.review_pending) {
            k.review_pending = false;
            k.reconsidered = true;
            // A subsequent confirmed retirement of the passed car removes the obligation to yield.
            auto peer = std::find_if(cars_.begin(), cars_.end(),
                                     [&](const auto &v) { return v.spec.id == k.other; });
            bool pushed = std::any_of(
                direction_.cases.begin(), direction_.cases.end(), [&](const Case &other) {
                    return other.id < k.id && other.other == k.entry &&
                           other.reason == "avoidable-contact" && k.opened - other.opened <= 2;
                });
            if ((k.remedy == Remedy::give_back && peer != cars_.end() && peer->state.retired) ||
                (k.reason == "avoidable-contact" && pushed)) {
                k.remedy = Remedy::none;
                k.status = Verdict::reviewed;
                if (sp.serving == k.id) {
                    sp.serving = 0;
                    sp.service_kind = Remedy::none;
                    sp.hold_until = 0;
                    sp.hold_complete = false;
                }
            }
            decision("steward-review");
        }
        if (k.status == Verdict::investigating) {
            if (tick_ + 1 - k.opened < 50 && sp.finish < 0)
                continue;
            const auto &m = k.evidence;
            if (k.reason == "pit-speed")
                k.remedy = m.at("excess_m_s") > (rules.pit_drive_through ? 10. / 3.6 : 6.)
                               ? Remedy::stop_go
                           : rules.pit_drive_through ? Remedy::drive_through
                                                     : Remedy::time;
            else if (k.reason == "vsc-delta" || k.reason == "unsafe-release")
                k.remedy = Remedy::drive_through;
            else if (k.reason == "false-start")
                k.remedy = Remedy::time;
            else if (k.reason == "restricted-pass")
                k.remedy = Remedy::give_back;
            else if (k.reason == "track-limits") {
                bool advantage = m.contains("time_gained_s") &&
                                 m.contains("timing_uncertainty_s") &&
                                 m.contains("shortened_by_m") && m.at("shortened_by_m") > .5 &&
                                 m.at("time_gained_s") > m.at("timing_uncertainty_s");
                k.remedy = m.contains("forced_off") && m.at("forced_off") != 0 &&
                                   m.at("gained_places") == 0
                               ? Remedy::none
                           : m.at("gained_places") > 0            ? Remedy::give_back
                           : advantage || m.at("excursions") >= 4 ? Remedy::time
                                                                  : Remedy::warning;
            } else if (k.reason == "avoidable-contact" || k.reason == "late-braking-contact" ||
                       k.reason == "crowding-contact" || k.reason == "loss-of-control-contact")
                k.remedy = Remedy::time;
            else
                k.remedy = Remedy::none;
            if (!c.spec.service.allowed &&
                (k.remedy == Remedy::drive_through || k.remedy == Remedy::stop_go))
                k.remedy = Remedy::time;
            k.decided = tick_ + 1;
            k.due_lap = s.completed_laps + rules.deadline_laps;
            k.status = (k.remedy == Remedy::none || k.remedy == Remedy::warning) ? Verdict::served
                                                                                 : Verdict::ordered;
            decision("steward-decision");
        }
        if (k.status != Verdict::ordered)
            continue;
        if (k.decided < tick_ && c.counted_lap && direction_.mode != Neutral::green)
            ++k.due_lap;
        if (direction_.mode == Neutral::red || direction_.mode == Neutral::restarting) {
            if (k.remedy == Remedy::give_back)
                ++k.yield_paused;
            continue;
        }
        if (k.remedy == Remedy::give_back) {
            auto peer = std::find_if(cars_.begin(), cars_.end(),
                                     [&](const auto &v) { return v.spec.id == k.other; });
            if (peer != cars_.end() && (progress(c) < progress(*peer) || !running(*peer))) {
                k.status = Verdict::served;
                decision("penalty-served");
            } else if (tick_ - k.decided - k.yield_paused > 750 || sp.finish >= 0) {
                k.remedy = Remedy::time;
                decision("steward-decision");
            }
        } else if (k.remedy == Remedy::drive_through || k.remedy == Remedy::stop_go ||
                   k.remedy == Remedy::time) {
            if (!running(c))
                continue;
            bool mandatory = k.remedy != Remedy::time;
            if (sp.serving)
                continue;
            if (mandatory && s.stop.phase == Phase::track && s.command.automatic &&
                direction_.mode == Neutral::green) {
                request_stop(c, ServiceRequest{true}, tick_ + 1, batch, cars_);
                sp.serving = k.id;
            } else if (!mandatory && s.stop.phase == Phase::inbound && s.stop.entered >= k.decided)
                sp.serving = k.id;
            else if (s.stop.phase == Phase::requested &&
                     (!mandatory ||
                      (direction_.mode == Neutral::green && s.stop.jobs.tyres.empty() &&
                       s.stop.jobs.driver.empty() && !s.stop.jobs.repair && s.stop.jobs.fuel == 0)))
                sp.serving = k.id;
            if (sp.serving == k.id) {
                sp.service_kind = k.remedy;
                sp.hold_s = k.remedy == Remedy::stop_go ? rules.hold_s : rules.time_s;
                sp.hold_until = 0;
                sp.hold_complete = false;
            }
        }
    }
    std::erase_if(open_cases_, [&](size_t idx) {
        const auto &k = direction_.cases[idx];
        return k.status != Verdict::ordered && k.status != Verdict::investigating &&
               !k.review_pending;
    });
}

void Dynamics::officiate(size_t first, Batch &batch, const std::vector<size_t> &order) {
    auto &rc = direction_;
    const auto &rules = env_.rules;
    const auto len = track_.ribbon(Road::circuit).length();
    auto lookup = [&](const std::string &id) -> Vehicle & {
        return *std::lower_bound(cars_.begin(), cars_.end(), id,
                                 [](const auto &v, const auto &key) { return v.spec.id < key; });
    };
    auto obstacle = [&](Vehicle &c, bool recovery) {
        if (std::any_of(rc.hazards.begin(), rc.hazards.end(), [&](const auto &h) {
                return h.entry == c.spec.id && h.recovery == recovery;
            }))
            return;
        auto &s = c.state;
        bool on_line = s.cursor.road == Road::circuit && s.d <= c.frame.section.left &&
                       s.d >= -c.frame.section.right;
        rc.hazards.push_back({c.spec.id, race_station(track_, s.cursor), s.d,
                              tick_ + 1 + (recovery ? 1500 : 400), recovery, on_line});
        notice(batch, c, recovery ? "recovery-dispatched" : "debris-reported", tick_ + 1,
               on_line ? "track" : "verge")
            .measures = {{"station_m", rc.hazards.back().station}, {"offset_m", s.d}};
    };
    size_t end = batch.events.size();
    for (size_t i = first; i < end; ++i) {
        // Investigations append to the event vector; copy evidence before doing so.
        const auto e = batch.events[i];
        auto &c = lookup(e.entry);
        const auto &m = e.measures;
        auto &s = c.state;
        if (e.kind == "pit-release")
            s.sport.released_at = tick_ + 1;
        if (e.kind == "contact") {
            auto &peer = lookup(e.other);
            investigate_contact(c, peer, m, batch);
            if (m.at("closing_m_s") > 6)
                obstacle(c, false);
        } else if (e.kind == "safety-car-contact") {
            investigate(c, "", "safety-car-contact", m, batch);
            if (m.at("closing_m_s") > 6)
                obstacle(c, false);
        } else if (e.kind == "false-start")
            investigate(c, "", "false-start",
                        {{"release_s", s.mind.green_tick * dt}, {"motion_s", e.time}}, batch);
        else if ((e.kind == "pit-exit" || e.kind == "time-hold-complete") && s.sport.serving) {
            auto &sp = s.sport;
            auto &k = rc.cases.at(sp.serving - 1);
            if (k.remedy == Remedy::drive_through || sp.hold_complete) {
                k.status = Verdict::served;
                auto &fact = notice(batch, c, "penalty-served", tick_ + 1, name(k.remedy));
                fact.sequence = k.id;
            }
            sp.hold_complete = false;
            sp.serving = 0;
            sp.hold_until = 0;
            sp.hold_s = 0;
            sp.service_kind = Remedy::none;
        }
    }
    // A competitor who has exhausted the service deadline cannot trigger the
    // chequered flag on this crossing. A lawful pit entry still in progress counts.
    if (rc.mode == Neutral::green) {
        for (auto idx : open_cases_) {
            auto &k = rc.cases[idx];
            if (k.status != Verdict::ordered ||
                (k.remedy != Remedy::drive_through && k.remedy != Remedy::stop_go))
                continue;
            auto &c = lookup(k.entry);
            auto &s = c.state;
            auto &sp = s.sport;
            if (!running(c) || s.completed_laps < k.due_lap ||
                (sp.serving == k.id && s.cursor.road == Road::pit))
                continue;
            sp.excluded = s.retired = true;
            cancel_retired_stop(s, tick_ + 1);
            sp.serving = 0;
            sp.service_kind = Remedy::none;
            sp.hold_until = 0;
            k.remedy = Remedy::exclusion;
            k.status = Verdict::served;
            auto &fact = notice(batch, c, "steward-decision", tick_ + 1, name(k.remedy), k.other);
            fact.sequence = k.id;
            fact.measures = {{"case", double(k.id)}, {"due_lap", double(k.due_lap)}};
        }
    }
    auto leader =
        std::find_if(order.begin(), order.end(), [&](size_t i) { return running(cars_[i]); });
    for (size_t rank = 0; rank < order.size(); ++rank) {
        auto &c = cars_[order[rank]];
        auto &s = c.state;
        auto &sp = s.sport;
        if (s.retired && !sp.removed)
            obstacle(c, true);
        if (!running(c) || rc.mode == Neutral::red || rc.mode == Neutral::restarting)
            continue;
        if (sp.awaiting_pit_exit) {
            double station = sp.start_progress - std::floor(sp.start_progress / len) * len;
            double moved = progress(c) - sp.start_progress;
            if (s.cursor.road == Road::pit ||
                (moved > 0 && forward(station, track_.exit(), len) <= moved))
                sp.awaiting_pit_exit = false;
        }
        bool pit = s.cursor.road == Road::pit;
        double excess = pit ? s.v - c.spec.service.limit : 0.;
        if (excess > .55 && !sp.pit_fast) {
            sp.pit_fast = true;
            investigate(c, "", "pit-speed",
                        {{"speed_m_s", s.v},
                         {"excess_m_s", excess},
                         {"limit_m_s", c.spec.service.limit},
                         {"station_m", s.cursor.s}},
                        batch);
        }
        if (!pit)
            sp.pit_fast = false;
        if (sp.flag == 4 && !pit) {
            double ref = reference(c, rules);
            sp.delta += dt - (progress(c) - sp.start_progress) / ref;
            // The sector must contain a compliant delta. Check at the exit,
            // not on the first negative sample of an otherwise legal sector.
            sp.had_delta |= sp.delta >= -.02;
            double sector = len / std::ceil(len / 150.);
            bool gate = std::floor(progress(c) / sector) != std::floor(sp.start_progress / sector);
            bool violation = rules.full_course_yellow ? s.v > rules.caution_speed + .55
                                                      : gate && !sp.had_delta && sp.delta < -.1;
            if (gate)
                sp.had_delta = sp.delta >= -.02;
            if (violation && !sp.delta_fast && tick_ - rc.since > 100) {
                investigate(c, "", "vsc-delta",
                            {{"delta_s", sp.delta}, {"reference_m_s", ref}, {"speed_m_s", s.v}},
                            batch);
                sp.delta_fast = true;
            }
        }
        double half = .5 * (std::abs(std::cos(s.heading)) * c.spec.width +
                            std::abs(std::sin(s.heading)) * c.spec.length);
        bool off =
            !pit && (s.d - half > c.frame.section.left || s.d + half < -c.frame.section.right);
        // Marshals intervene after a sustained, unsuccessful autonomous recovery.
        // A queue, a red signal, or a driver making progress cannot trigger a tow.
        if (off && s.mind.jam && s.command.automatic && sp.flag != 6 && s.v < 1.) {
            if (sp.stranded_since < 0 || s.distance - sp.stranded_distance > c.spec.length) {
                sp.stranded_since = tick_;
                sp.stranded_distance = s.distance;
            } else if (tick_ - sp.stranded_since >= 3000) {
                auto &e = notice(batch, c, "retirement", tick_ + 1, "marshal-assistance");
                e.measures = {{"station_m", s.cursor.s},
                              {"offset_m", s.d},
                              {"attempt_s", (tick_ - sp.stranded_since) * dt},
                              {"progress_m", s.distance - sp.stranded_distance}};
                s.retired = true;
                cancel_retired_stop(s, tick_ + 1);
                obstacle(c, true);
                continue;
            }
        } else
            sp.stranded_since = -1;
        bool clear_run =
            rank == 0 || progress(cars_[order[rank - 1]]) - progress(c) > std::max(12., s.v);
        record_clean_times(c,
                           !off && !sp.outside && !pit && !s.contacted && clear_run &&
                               sp.flag == 0 && s.stop.phase == Phase::track,
                           sp.start_progress, progress(c), len, tick_);
        if (off && !sp.outside) {
            sp.departure_speed = s.v;
            sp.departure_water = c.reading.water;
            sp.excursion_compromised = false;
            sp.forced_excursion = sp.forced_off_until > tick_;
            sp.outside_rank = s.mind.position;
            sp.outside_at = progress(c);
            sp.left_tick = tick_ + 1;
            sp.legal_path_lower_m = sp.excursion_driven_m = 0.;
            sp.outside_peer = rank > 0 && cars_[order[rank - 1]].state.cursor.road == Road::circuit
                                  ? cars_[order[rank - 1]].spec.id
                                  : "";
        }
        if ((off || sp.outside) &&
            (s.contacted || sp.flag != 0 || std::abs(c.reading.water - sp.departure_water) > .2))
            sp.excursion_compromised = true;
        if (!off && sp.outside && !pit && progress(c) > sp.outside_at + 2.) {
            std::string peer = sp.outside_peer;
            bool passed = !peer.empty() && running(lookup(peer)) &&
                          lookup(peer).state.cursor.road == Road::circuit &&
                          lookup(peer).state.v > 3 && progress(c) > progress(lookup(peer));
            int gain = passed ? std::max(0, int(sp.outside_rank) - int(rank + 1)) : 0;
            std::map<std::string, double> evidence = {
                {"excursions", double(sp.forced_excursion ? sp.limits : ++sp.limits)},
                {"gained_places", double(gain)},
                {"forced_off", double(sp.forced_excursion)},
                {"legal_path_lower_m", sp.legal_path_lower_m},
                {"driven_m", sp.excursion_driven_m},
                {"shortened_by_m", std::max(0., sp.legal_path_lower_m - sp.excursion_driven_m)},
                {"excursion_s", (tick_ + 1 - sp.left_tick) * dt},
                {"left_at_m", sp.outside_at},
                {"rejoined_at_m", progress(c)}};
            compare_clean_passage(c, progress(c), len, evidence);
            if (c.spec.service.timed_qualifying && !sp.forced_excursion) {
                // A driver knows the transponder station and his speed at departure.
                // Use that evidence to brake earlier on the next visit to this bend.
                auto &notes = sp.corner_entry_speeds;
                notes.resize(size_t(std::ceil(len / 50.)), 0.);
                double station = std::fmod(std::fmod(sp.outside_at, len) + len, len);
                auto &target = notes.at(size_t(station / 50.));
                double observed = std::max(8., std::round(sp.departure_speed * .87));
                target = target > 0 ? std::min(target, observed) : observed;
            }
            investigate(c, peer, "track-limits", std::move(evidence), batch);
        }
        sp.outside = off;
        if (sp.flag > 0 && sp.flag != 3 && !pit && s.mind.position > int(rank + 1)) {
            for (size_t j = rank + 1; j < order.size(); ++j) {
                auto &v = cars_[order[j]];
                double gap = progress(c) - progress(v);
                if (v.state.mind.position > 0 && v.state.mind.position < s.mind.position &&
                    v.state.cursor.road == Road::circuit && running(v) && v.state.v > 3 &&
                    gap >= 0 && gap < 8) {
                    investigate(c, v.spec.id, "restricted-pass",
                                {{"gap_m", gap},
                                 {"flag", double(sp.flag)},
                                 {"speed_m_s", s.v},
                                 {"other_speed_m_s", v.state.v}},
                                batch);
                }
            }
        }
        if (c.counted_lap) {
            if (rules.extra_lap && !rc.final_lap && leader != order.end() &&
                order[rank] == *leader && rules.duration_s > 0 &&
                race_clock(s.last_gate) >= rules.duration_s)
                rc.final_lap = s.completed_laps + 1;
            if (rc.chequered < 0 && leader != order.end() && order[rank] == *leader &&
                ((rules.max_elapsed_s && s.last_gate >= rules.max_elapsed_s) ||
                 (rules.distance_laps && s.completed_laps >= rules.distance_laps) ||
                 (rules.duration_s > 0 && race_clock(s.last_gate) >= rules.duration_s &&
                  (!rules.extra_lap || s.completed_laps >= rc.final_lap))))
                rc.chequered = s.last_gate;
            if (rc.chequered >= 0 && s.last_gate >= rc.chequered) {
                sp.finish = race_clock(s.last_gate);
                sp.finish_laps = s.completed_laps;
                notice(batch, c, "chequered", tick_ + 1).measures = {{"finish_s", sp.finish}};
            }
        }
    }
    decide_cases(batch);
    if (rc.chequered < 0 && std::none_of(cars_.begin(), cars_.end(), running)) {
        rc.chequered = (tick_ + 1) * dt;
        notice(batch, cars_.front(), "race-ended", tick_ + 1, "no-running-entries");
    }
}
void Dynamics::review(int id, const std::string &entry) {
    if (!env_.rules.review || id < 1 || size_t(id) > direction_.cases.size())
        throw std::invalid_argument("review unavailable under session regulations");
    auto &k = direction_.cases[id - 1];
    if (k.entry != entry || k.status != Verdict::ordered || k.reconsidered || k.review_pending ||
        tick_ - k.decided > 15000)
        throw std::invalid_argument("case ineligible for review");
    k.review_pending = true;
}
std::vector<Classification> Dynamics::classification() const {
    std::vector<Classification> result;
    for (const auto &c : cars_) {
        auto &s = c.state;
        auto &sp = s.sport;
        double penalty = 0;
        for (const auto &k : direction_.cases) {
            if (k.entry != c.spec.id || k.status != Verdict::ordered)
                continue;
            if (k.remedy == Remedy::drive_through)
                penalty += env_.rules.drive_conversion;
            else if (k.remedy == Remedy::stop_go)
                penalty += env_.rules.stop_conversion;
            else if (k.remedy == Remedy::time || k.remedy == Remedy::give_back)
                penalty += env_.rules.time_s;
        }
        result.push_back(
            {c.spec.id,
             sp.excluded      ? "disqualified"
             : s.retired      ? "retired"
             : sp.finish >= 0 ? "finished"
                              : "running",
             0, sp.finish >= 0 ? sp.finish_laps : s.completed_laps,
             sp.finish >= 0 ? sp.finish : std::max(0., s.last_gate - sp.lap_suspension_s),
             penalty});
    }
    auto car = [&](const auto &id) -> const Vehicle & {
        return *std::lower_bound(cars_.begin(), cars_.end(), id,
                                 [](const auto &c, const auto &key) { return c.spec.id < key; });
    };
    std::stable_sort(result.begin(), result.end(), [&](const auto &a, const auto &b) {
        if ((a.status == "disqualified") != (b.status == "disqualified"))
            return b.status == "disqualified";
        if (a.laps != b.laps)
            return a.laps > b.laps;
        if ((a.status == "finished") != (b.status == "finished"))
            return a.status == "finished";
        if (a.status == "finished" && direction_.ended_under_red &&
            a.elapsed + a.penalty == b.elapsed + b.penalty)
            return car(a.entry).state.sport.suspended_progress >
                   car(b.entry).state.sport.suspended_progress;
        if (a.status == "finished")
            return a.elapsed + a.penalty < b.elapsed + b.penalty;
        if (direction_.mode == Neutral::red || direction_.mode == Neutral::restarting)
            return car(a.entry).state.sport.suspended_progress >
                   car(b.entry).state.sport.suspended_progress;
        if (a.status == "retired" && b.status == "retired" && a.elapsed != b.elapsed)
            return a.elapsed < b.elapsed;
        return progress(car(a.entry)) > progress(car(b.entry));
    });
    std::int64_t reference_laps = 0;
    for (const auto &row : result)
        if (row.status == "finished")
            reference_laps = std::max(reference_laps, row.laps);
    if (!reference_laps && !result.empty() && result.front().status != "disqualified")
        reference_laps = result.front().laps;
    int place = 0;
    std::map<std::string, int> class_places;
    for (auto &r : result) {
        if (r.status == "disqualified")
            continue;
        if (direction_.chequered >= 0 && r.status != "running" &&
            ((r.laps == 0 && reference_laps == 0) ||
             r.laps < std::floor(reference_laps * env_.rules.classified_fraction) ||
             (env_.rules.must_finish && r.status == "retired"))) {
            r.status = "not-classified";
            continue;
        }
        r.place = ++place;
        r.class_place = ++class_places[car(r.entry).spec.driver.category];
    }
    return result;
}
void Dynamics::restore_world(std::vector<Pavement::Strip> strips,
                             std::vector<StationWeather> stations, RaceControl rc) {
    auto valid = [&](bool ok) {
        if (!ok)
            throw std::invalid_argument("invalid race control checkpoint");
    };
    auto known = [&](const std::string &id) {
        return std::any_of(cars_.begin(), cars_.end(),
                           [&](const auto &c) { return c.spec.id == id; });
    };
    valid(rc.resume_at >= 0 &&
          (!rc.resume_at || (rc.resume_at >= tick_ && rc.mode == Neutral::virtual_car)));
    valid(rc.final_lap >= 0 && rc.final_lap < 1000000000);
    valid(rc.mode >= Neutral::green && rc.mode <= Neutral::restarting && rc.since >= 0 &&
          rc.since <= tick_);
    valid(rc.safety_car.s >= 0 && rc.safety_car.s < track_.ribbon(rc.safety_car.road).length() &&
          rc.speed >= 0 && rc.speed <= 100 && rc.suspended_s >= 0 &&
          rc.suspended_s <= tick_ * dt + .01 && rc.chequered >= -1 && rc.chequered <= tick_ * dt);
    std::set<std::string> seen;
    for (const auto &id : rc.restart_order)
        valid(known(id) && seen.insert(id).second);
    seen.clear();
    valid(!rc.ended_under_red || (rc.mode == Neutral::red && rc.chequered >= 0));
    for (const auto &id : rc.train)
        valid(known(id) && seen.insert(id).second);
    for (const auto &h : rc.hazards)
        valid(known(h.entry) && h.cleared_at >= tick_ && h.station >= 0 &&
              h.station <= track_.ribbon(Road::circuit).length() && std::isfinite(h.offset));
    for (size_t i = 0; i < rc.cases.size(); ++i) {
        const auto &k = rc.cases[i];
        valid(k.id == int(i + 1) && known(k.entry) && (k.other.empty() || known(k.other)) &&
              k.opened >= 0 && k.opened <= tick_ && k.decided >= 0 && k.decided <= tick_ &&
              k.remedy >= Remedy::none && k.remedy <= Remedy::exclusion &&
              k.status >= Verdict::investigating && k.status <= Verdict::reviewed);
        for (const auto &[key, val] : k.evidence)
            valid(std::isfinite(val));
        if (k.reason == "pit-speed")
            valid(k.evidence.contains("excess_m_s"));
        if (k.reason == "track-limits")
            valid(k.evidence.contains("gained_places") && k.evidence.contains("excursions"));
    }
    for (const auto &c : cars_) {
        const auto &sp = c.state.sport;
        valid(sp.serving >= 0 && size_t(sp.serving) <= rc.cases.size() && sp.flag >= 0 &&
              sp.flag <= 7 && sp.finish_laps >= 0 && sp.finish_laps <= c.state.completed_laps &&
              std::isfinite(sp.start_progress) &&
              (sp.outside_peer.empty() || known(sp.outside_peer)) && sp.limits >= 0 &&
              std::isfinite(sp.delta) && std::isfinite(sp.outside_at) && sp.outside_rank >= 0 &&
              sp.outside_rank <= cars_.size() && sp.finish >= -1 && sp.finish <= tick_ * dt &&
              (!sp.removed || c.state.retired || c.state.stop.phase == Phase::garage) && (!sp.excluded || c.state.retired));
        for (const auto &a : {sp.previous, sp.recent})
            valid(a.tick >= -1 && a.tick <= tick_ && std::isfinite(a.progress) &&
                  std::isfinite(a.offset) && a.speed >= 0 && a.speed <= 200);
        const int count = int(std::ceil(track_.ribbon(Road::circuit).length() / 10.));
        valid(sp.corner_entry_speeds.empty() || sp.corner_entry_speeds.size() ==
              size_t(std::ceil(track_.ribbon(Road::circuit).length() / 50.)));
        for (double speed : sp.corner_entry_speeds)
            valid(speed >= 0 && speed <= 200);
        valid(sp.passages.size() <= 4 && sp.last_impact_tick >= -1000 &&
              sp.last_impact_tick <= tick_ && sp.forced_off_until >= 0 &&
              sp.forced_off_until <= tick_ + 50);
        double last_lap = -1, last_wall = -1;
        for (const auto &gate : sp.passages) {
            valid(gate[0] == std::floor(gate[0]) && gate[0] > last_lap &&
                  gate[0] <= c.state.completed_laps && gate[1] > last_wall &&
                  gate[1] <= tick_ * dt && gate[2] >= 0 && gate[2] <= gate[1]);
            last_lap = gate[0];
            last_wall = gate[1];
        }
        valid(sp.timing_gate >= -1 && sp.gate_time >= 0 && sp.gate_time <= tick_ * dt &&
              std::isfinite(sp.suspended_progress) && sp.lap_suspension_s >= 0 &&
              sp.lap_suspension_s <= rc.suspended_s && sp.departure_speed >= 0 &&
              sp.departure_speed <= 200 && sp.departure_water >= 0 && sp.departure_water <= 100);
        for (const auto &[bin, a] : sp.clean_times)
            valid(bin >= 0 && bin < count && a[0] >= 0 && a[1] > a[0] && a[1] <= tick_ * dt &&
                  a[2] >= 0 && a[2] <= 200 && a[3] >= 0 && a[3] <= 100 && a[4] >= 0 &&
                  a[4] < std::max(size_t(1), c.spec.service.sets.size()) && a[5] >= 0 &&
                  a[5] <= 1e9);
        valid(sp.left_tick >= 0 && sp.left_tick <= tick_ && std::isfinite(sp.legal_path_lower_m) &&
              std::isfinite(sp.excursion_driven_m) && sp.excursion_driven_m >= 0);
        valid(sp.stranded_since >= -1 && sp.stranded_since <= tick_ && sp.stranded_distance >= 0 &&
              sp.stranded_distance <= c.state.distance);
        valid(sp.released_at >= -1000 && sp.released_at <= tick_ && sp.hold_until >= 0 &&
              sp.hold_s >= 0 && sp.hold_s <= 120);
        if (sp.serving)
            valid(rc.cases[sp.serving - 1].entry == c.spec.id &&
                  rc.cases[sp.serving - 1].remedy == sp.service_kind);
    }
    if (rc.restart_order.empty() && (rc.mode == Neutral::red || rc.mode == Neutral::restarting)) {
        std::vector<std::pair<double, std::string>> field;
        for (auto &c : cars_)
            if (running(c)) {
                c.state.sport.suspended_progress = progress(c);
                field.emplace_back(progress(c), c.spec.id);
            }
        std::sort(field.begin(), field.end(), std::greater<>());
        for (const auto &[distance, id] : field)
            rc.restart_order.push_back(id);
    }
    pavement_.restore(std::move(strips), std::move(stations));
    direction_ = std::move(rc);
    open_cases_.clear();
    for (size_t i = 0; i < direction_.cases.size(); ++i) {
        const auto &k = direction_.cases[i];
        if (k.status == Verdict::investigating || k.status == Verdict::ordered || k.review_pending)
            open_cases_.push_back(i);
    }
}
} // namespace race

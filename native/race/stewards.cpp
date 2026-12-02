#include "dynamics.hpp"
#include <algorithm>
#include <cmath>
#include <string_view>

namespace race {
// Timing posts use identical distances on the current and reference lap. Keep only
// complete green-flag intervals, indexed by station rather than unbounded race history.
void record_clean_times(Vehicle &car, bool legal, double from, double to, double len,
                        std::int64_t tick) {
    auto &sp = car.state.sport;
    if (!legal || to <= from) {
        sp.timing_gate = -1;
        return;
    }
    int count = int(std::ceil(len / 10.));
    double step = len / count;
    auto gate = std::int64_t(std::floor(to / step));
    if (gate < 0 || gate == std::int64_t(std::floor(from / step)))
        return;
    double stamp = (tick + (gate * step - from) / (to - from)) * dt;
    if (sp.timing_gate >= 0 && gate == sp.timing_gate + 1 && stamp > sp.gate_time) {
        sp.clean_times[int(sp.timing_gate % count)] = {sp.gate_time,
                                                       stamp,
                                                       sp.gate_speed,
                                                       sp.gate_water,
                                                       double(car.state.stop.mounted),
                                                       double(sp.timing_gate / count)};
    }
    sp.timing_gate = gate;
    sp.gate_time = stamp;
    sp.gate_speed = car.state.v;
    sp.gate_water = car.reading.water;
}
void compare_clean_passage(const Vehicle &car, double end, double len,
                           std::map<std::string, double> &m) {
    const auto &sp = car.state.sport;
    int count = int(std::ceil(len / 10.));
    double step = len / count;
    auto first = std::int64_t(std::floor(sp.outside_at / step));
    auto last = std::int64_t(std::ceil(end / step)) - 1;
    if (first < 0 || last < first || last - first >= count || sp.excursion_compromised)
        return;
    double reference = 0., prev_end = -1., uncertainty = 2 * dt;
    for (auto gate = first; gate <= last; ++gate) {
        auto it = sp.clean_times.find(int(gate % count));
        if (it == sp.clean_times.end())
            return;
        const auto &a = it->second;
        if (a[5] >= double(gate / count) || a[4] != car.state.stop.mounted ||
            std::abs(a[3] - sp.departure_water) > .2 ||
            (prev_end >= 0 && std::abs(a[0] - prev_end) > 1e-6) ||
            (gate == first && std::abs(a[2] - sp.departure_speed) > 3.))
            return;
        double covered = std::min(end, (gate + 1) * step) - std::max(sp.outside_at, gate * step);
        double portion = std::clamp(covered / step, 0., 1.);
        reference += portion * (a[1] - a[0]);
        // Partial-bin interpolation cannot prove a saving smaller than its error bound.
        if (portion < 1. - 1e-8)
            uncertainty += std::max(portion, 1. - portion) * (a[1] - a[0]);
        prev_end = a[1];
    }
    m["clean_reference_s"] = reference;
    m["time_gained_s"] = reference - m.at("excursion_s");
    m["timing_uncertainty_s"] = uncertainty;
}

void Dynamics::investigate_contact(Vehicle &c, Vehicle &peer,
                                   const std::map<std::string, double> &m, Batch &batch) {
    const double len = track_.ribbon(Road::circuit).length();
    auto &rear = m.at("longitudinal_m") >= 0 ? c : peer;
    auto &front = &rear == &c ? peer : c;
    bool independent = tick_ - c.state.sport.last_impact_tick > 50 &&
                       tick_ - peer.state.sport.last_impact_tick > 50;
    c.state.sport.last_impact_tick = peer.state.sport.last_impact_tick = tick_;
    bool first_rear = &rear == &c;
    double relative = (m.at("first_speed_m_s") - m.at("second_speed_m_s")) * (first_rear ? 1 : -1);
    double brake = m.at(first_rear ? "first_brake" : "second_brake");
    bool same_course = m.at("alignment") > .9 && std::abs(m.at("first_yaw_rad")) < .3 &&
                       std::abs(m.at("second_yaw_rad")) < .3;
    const auto &prior = rear.state.sport.previous, &ahead = front.state.sport.previous;
    double prior_gap = std::remainder(ahead.progress - prior.progress, len) -
                       .5 * (rear.spec.length + front.spec.length);
    double closing = std::max(0., prior.speed - ahead.speed);
    double braking_distance = .22 * closing + closing * closing / (2. * 6.);
    bool had_time =
        prior.tick >= 0 && prior.tick == ahead.tick && prior.on_track && ahead.on_track &&
        prior_gap >= braking_distance && closing > 1 &&
        std::abs(prior.offset - ahead.offset) < .5 * (rear.spec.width + front.spec.width);
    bool late_braking = had_time && brake >= .25 && prior.brake < .15 &&
                        rear.state.sport.recent.brake < .2 &&
                        rear.state.sport.recent.tick > prior.tick &&
                        front.state.sport.recent.speed >= ahead.speed - 1.5;
    bool avoidable = independent && had_time && m.at("closing_m_s") > 3 && relative > 4 &&
                     same_course && m.at("overlap_m") < .2 * rear.spec.length &&
                     (brake < .25 || late_braking) && m.at("first_space_m") > rear.spec.width &&
                     front.state.v > 2. && !prior.disturbed && !ahead.disturbed &&
                     !rear.state.parts[brakes].failed;
    auto compromised_release = [&](const Vehicle &leaving, const Vehicle &priority) {
        const auto &l = leaving.state, &p = priority.state;
        if (l.cursor.road != Road::pit || p.sport.previous.tick < 0 || p.v < 3. ||
            std::abs(p.heading) > .35 || m.at("closing_m_s") <= 1.)
            return false;
        if (p.cursor.road == Road::pit)
            return tick_ - l.sport.released_at < 75 && p.stop.phase != Phase::release &&
                   std::abs(p.d) < priority.spec.width && p.sport.previous.speed > 3.;
        if (l.cursor.s < leaving.merge_pit - leaving.spec.length || !p.sport.previous.on_track ||
            std::abs(p.d) > std::max(priority.frame.section.left, priority.frame.section.right))
            return false;
        double available = std::remainder(leaving.merge_main - p.sport.previous.progress, len);
        double required = p.sport.previous.speed * .8 + priority.spec.length;
        return available >= 0 && available < required;
    };
    bool first_release = compromised_release(c, peer),
         second_release = compromised_release(peer, c);
    bool merge = first_release != second_release;
    const auto &first = c.state.sport.previous, &second = peer.state.sport.previous;
    bool history = independent && first.tick >= 0 && first.tick == second.tick && first.on_track &&
                   second.on_track && !first.disturbed && !second.disturbed && !m.at("first_pit") &&
                   !m.at("second_pit") && m.at("closing_m_s") > .35;
    double old_overlap = .5 * (c.spec.length + peer.spec.length) -
                         std::abs(std::remainder(first.progress - second.progress, len));
    auto lateral = [&](const Vehicle &actor, const Vehicle &victim, bool is_first) {
        const auto &a = actor.state.sport.previous, &b = victim.state.sport.previous;
        double side = b.offset > a.offset ? 1. : -1.;
        double d = m.at(is_first ? "first_offset_m" : "second_offset_m");
        double victim_d = m.at(is_first ? "second_offset_m" : "first_offset_m");
        double edge = side > 0 ? actor.frame.section.left : actor.frame.section.right;
        return std::array<double, 3>{side * (d - a.offset), side * (victim_d - b.offset),
                                     edge - side * d - .5 * actor.spec.width};
    };
    auto u = lateral(c, peer, true), v = lateral(peer, c, false);
    auto squeezed = [&](const auto &trace, const Vehicle &victim) {
        return history && same_course && old_overlap > .3 * victim.spec.length &&
               m.at("overlap_m") > .25 * victim.spec.length && trace[0] > .4 && trace[1] >= -.15 &&
               trace[2] < victim.spec.width - .1;
    };
    auto lost = [&](const Vehicle &who, const Approach &a, const Approach &b, const auto &trace,
                    double yaw) {
        return history && a.speed > 5 &&
               (std::abs(a.yaw) > .45 || std::abs(a.lateral_v) > .25 * a.speed) &&
               std::abs(yaw) > .35 && std::abs(b.yaw) < .22 && std::abs(b.lateral_v) < 2.5 &&
               !who.state.parts[brakes].failed && trace[0] > .4 && trace[1] >= -.25;
    };
    bool squeeze_u = squeezed(u, peer), squeeze_v = squeezed(v, c);
    bool loss_u = lost(c, first, second, u, m.at("first_yaw_rad"));
    bool loss_v = lost(peer, second, first, v, m.at("second_yaw_rad"));
    const char *reason = "racing-contact";
    Vehicle *subject_ptr = &rear;
    if (merge) {
        reason = "unsafe-release";
        subject_ptr = first_release ? &c : &peer;
    } else if (squeeze_u != squeeze_v) {
        reason = "crowding-contact";
        subject_ptr = squeeze_u ? &c : &peer;
    } else if (loss_u != loss_v) {
        reason = "loss-of-control-contact";
        subject_ptr = loss_u ? &c : &peer;
    } else if (avoidable)
        reason = late_braking ? "late-braking-contact" : "avoidable-contact";
    auto &subject = *subject_ptr;
    auto &other = &subject == &c ? peer : c;
    if (reason == std::string_view("crowding-contact"))
        other.state.sport.forced_off_until = tick_ + 50;
    auto evidence = m;
    evidence["closing_advantage_m_s"] = relative;
    if (history) {
        auto trace = &subject == &c ? u : v;
        evidence["prior_overlap_m"] = old_overlap;
        evidence["toward_other_m"] = trace[0];
        evidence["other_displacement_m"] = trace[1];
        evidence["room_at_edge_m"] = trace[2];
        evidence["other_width_m"] = other.spec.width;
        evidence["prior_yaw_rad"] = subject.state.sport.previous.yaw;
        evidence["prior_lateral_m_s"] = subject.state.sport.previous.lateral_v;
        evidence["prior_brake"] = subject.state.sport.previous.brake;
    }
    if (merge)
        evidence["fast_lane_speed_m_s"] = other.state.sport.previous.speed;
    if (prior.tick >= 0) {
        evidence["approach_gap_m"] = prior_gap;
        evidence["avoidance_distance_m"] = braking_distance;
        evidence["approach_s"] = prior.tick * dt;
    }
    investigate(subject, other.spec.id, reason, std::move(evidence), batch);
}
} // namespace race

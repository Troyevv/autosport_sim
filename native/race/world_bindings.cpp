#include "world_bindings.hpp"
#include <pybind11/stl.h>
#include <cmath>

namespace py = pybind11;
using namespace pybind11::literals;
namespace race {
namespace {
template <class T> void get(const py::dict &d, const char *key, T &value) {
    value = d[key].cast<T>();
}
template <class T> void get_enum(const py::dict &d, const char *key, T &value, int hi) {
    int i = d[key].cast<int>();
    if (i < 0 || i > hi)
        throw std::invalid_argument("invalid sporting enumeration");
    value = static_cast<T>(i);
}
template <class T, class F> void sporting_fields(T &s, F f) {
    f("prior_tick", s.previous.tick);
    f("prior_progress", s.previous.progress);
    f("prior_offset", s.previous.offset);
    f("prior_speed", s.previous.speed);
    f("prior_track", s.previous.on_track);
    f("recent_tick", s.recent.tick);
    f("recent_progress", s.recent.progress);
    f("recent_offset", s.recent.offset);
    f("recent_speed", s.recent.speed);
    f("recent_track", s.recent.on_track);
    f("removed", s.removed);
    f("excluded", s.excluded);
    f("outside", s.outside);
    f("pit_fast", s.pit_fast);
    f("delta_fast", s.delta_fast);
    f("had_delta", s.had_delta);
    f("flag", s.flag);
    f("limits", s.limits);
    f("serving", s.serving);
    f("delta", s.delta);
    f("outside_at", s.outside_at);
    f("legal_path_lower_m", s.legal_path_lower_m);
    f("excursion_driven_m", s.excursion_driven_m);
    f("left_tick", s.left_tick);
    f("outside_rank", s.outside_rank);
    f("finish", s.finish);
    f("start_progress", s.start_progress);
    f("outside_peer", s.outside_peer);
    f("finish_laps", s.finish_laps);
    f("stranded_since", s.stranded_since);
    f("stranded_distance", s.stranded_distance);
    f("released_at", s.released_at);
    f("hold_until", s.hold_until);
    f("hold_s", s.hold_s);
    f("hold_complete", s.hold_complete);
}
template <class T, class F> void case_fields(T &k, F f) {
    f("id", k.id);
    f("entry", k.entry);
    f("other", k.other);
    f("reason", k.reason);
    f("evidence", k.evidence);
    f("opened", k.opened);
    f("decided", k.decided);
    f("due_lap", k.due_lap);
    f("reconsidered", k.reconsidered);
    f("review_pending", k.review_pending);
}
Cursor point(double station, bool pit) {
    if (!std::isfinite(station))
        throw std::invalid_argument("invalid observation station");
    return {pit ? Road::pit : Road::circuit, station, 0};
}
} // namespace
py::dict sporting_state(const SportingState &s) {
    py::dict d;
    sporting_fields(s, [&](auto key, const auto &v) { d[key] = v; });
    d["service_kind"] = int(s.service_kind);
    return d;
}
SportingState load_sport(const py::dict &d) {
    SportingState s;
    sporting_fields(s, [&](auto key, auto &v) { get(d, key, v); });
    get_enum(d, "service_kind", s.service_kind, 6);
    return s;
}
void configure_world(Conditions &env, const py::dict &data) {
    if (data.contains("weather")) {
        auto w = data["weather"].cast<py::dict>();
        get(w, "wind_x_m_s", env.weather.wind_x);
        get(w, "wind_y_m_s", env.weather.wind_y);
        for (auto item : w["fronts"]) {
            auto f = item.cast<py::dict>();
            RainFront front;
            get(f, "start_s", front.start_s);
            get(f, "end_s", front.end_s);
            get(f, "centre", front.centre);
            get(f, "radius", front.radius);
            get(f, "drift_m_s", front.drift_m_s);
            get(f, "rain_mm_h", front.rate);
            env.weather.fronts.push_back(front);
        }
    }
    if (data.contains("rules")) {
        auto r = data["rules"].cast<py::dict>();
        auto &p = env.rules;
        get(r, "active", p.active);
        get(r, "sc", p.sc);
        get(r, "vsc", p.vsc);
        get(r, "review", p.review);
        get(r, "deadline_laps", p.deadline_laps);
        get(r, "time_s", p.time_s);
        get(r, "hold_s", p.hold_s);
        get(r, "drive_conversion", p.drive_conversion);
        get(r, "stop_conversion", p.stop_conversion);
        get(r, "caution_speed", p.caution_speed);
        get(r, "distance_laps", p.distance_laps);
        get(r, "duration_s", p.duration_s);
        get(r, "full_course_yellow", p.full_course_yellow);
        get(r, "must_finish", p.must_finish);
        get(r, "extra_lap", p.extra_lap);
        get(r, "pit_drive_through", p.pit_drive_through);
        get(r, "classified_fraction", p.classified_fraction);
        if (!(p.classified_fraction >= 0 && p.classified_fraction <= 1) ||
            !(p.time_s > 0 && p.time_s <= 120 && p.hold_s > 0 && p.hold_s <= 120 &&
              p.drive_conversion > 0 && p.drive_conversion <= 600 &&
              p.stop_conversion >= p.drive_conversion && p.stop_conversion <= 600))
            throw std::invalid_argument("invalid penalty tariff");
        if (p.distance_laps < 0 || p.distance_laps > 100000 ||
            !(p.duration_s >= 0 && p.duration_s <= 172800) || p.deadline_laps < 1 ||
            p.deadline_laps > 20 || !(p.caution_speed >= 2 && p.caution_speed <= 80))
            throw std::invalid_argument("invalid sporting regulations");
    }
}
py::dict world_checkpoint(const Dynamics &d) {
    const auto &p = d.pavement();
    const auto &rc = d.direction();
    std::vector<std::array<std::array<double, 3>, Pavement::lanes>> strips;
    for (const auto &strip : p.strips()) {
        auto &row = strips.emplace_back();
        for (size_t j = 0; j < row.size(); ++j)
            row[j] = {strip[j].water, strip[j].rubber, strip[j].temperature};
    }
    std::vector<std::array<double, 3>> sky;
    for (const auto &s : p.stations())
        sky.push_back({s.rain, s.previous_rain, s.air});
    py::list hazards, cases;
    for (const auto &h : rc.hazards)
        hazards.append(py::dict("entry"_a = h.entry, "station"_a = h.station, "offset"_a = h.offset,
                                "cleared_at"_a = h.cleared_at, "recovery"_a = h.recovery,
                                "obstructs"_a = h.obstructs));
    for (const auto &k : rc.cases) {
        py::dict row;
        case_fields(k, [&](auto key, const auto &v) { row[key] = v; });
        row["remedy"] = int(k.remedy);
        row["status"] = int(k.status);
        cases.append(row);
    }
    return py::dict("strips"_a = strips, "stations"_a = sky, "hazards"_a = hazards,
                    "cases"_a = cases, "mode"_a = int(rc.mode), "since"_a = rc.since,
                    "resume_at"_a = rc.resume_at, "train"_a = rc.train, "flooded"_a = rc.flooded,
                    "gathered"_a = rc.gathered, "sc_road"_a = int(rc.safety_car.road),
                    "sc_s"_a = rc.safety_car.s, "sc_lap"_a = rc.safety_car.lap,
                    "final_lap"_a = rc.final_lap, "sc_speed"_a = rc.speed,
                    "chequered"_a = rc.chequered, "suspended_s"_a = rc.suspended_s);
}
void load_world(Dynamics &d, const py::dict &w) {
    std::vector<Pavement::Strip> strips;
    for (auto item : w["strips"]) {
        auto values = item.cast<std::array<std::array<double, 3>, Pavement::lanes>>();
        auto &strip = strips.emplace_back();
        for (size_t j = 0; j < strip.size(); ++j)
            strip[j] = {values[j][0], values[j][1], values[j][2]};
    }
    std::vector<StationWeather> sky;
    for (auto item : w["stations"]) {
        auto a = item.cast<std::array<double, 3>>();
        sky.push_back({a[0], a[1], a[2]});
    }
    RaceControl rc;
    get_enum(w, "mode", rc.mode, 6);
    get_enum(w, "sc_road", rc.safety_car.road, 1);
    get(w, "sc_s", rc.safety_car.s);
    get(w, "sc_lap", rc.safety_car.lap);
    get(w, "sc_speed", rc.speed);
    get(w, "since", rc.since);
    get(w, "resume_at", rc.resume_at);
    get(w, "gathered", rc.gathered);
    get(w, "flooded", rc.flooded);
    get(w, "train", rc.train);
    get(w, "final_lap", rc.final_lap);
    get(w, "chequered", rc.chequered);
    get(w, "suspended_s", rc.suspended_s);
    for (auto item : w["hazards"]) {
        auto row = item.cast<py::dict>();
        auto &h = rc.hazards.emplace_back();
        get(row, "entry", h.entry);
        get(row, "station", h.station);
        get(row, "offset", h.offset);
        get(row, "cleared_at", h.cleared_at);
        get(row, "recovery", h.recovery);
        get(row, "obstructs", h.obstructs);
    }
    for (auto item : w["cases"]) {
        auto row = item.cast<py::dict>();
        auto &k = rc.cases.emplace_back();
        case_fields(k, [&](auto key, auto &v) { get(row, key, v); });
        get_enum(row, "remedy", k.remedy, 6);
        get_enum(row, "status", k.status, 3);
    }
    d.restore_world(std::move(strips), std::move(sky), std::move(rc));
}
void world_methods(py::class_<Dynamics> &type) {
    type.def("surface",
             [](const Dynamics &d, double station, double offset, bool pit) {
                 if (!std::isfinite(offset))
                     throw std::invalid_argument("invalid observation offset");
                 auto cursor = point(station, pit);
                 auto film = d.pavement().sample(cursor, offset);
                 auto sky = d.pavement().sky(cursor);
                 return py::dict("water_mm"_a = film.water, "rubber"_a = film.rubber,
                                 "asphalt_c"_a = film.temperature, "rain_mm_h"_a = sky.rain,
                                 "air_c"_a = sky.air);
             })
        .def("forecast",
             [](const Dynamics &d, double station, double horizon) {
                 auto range = d.pavement().forecast(point(station, false), horizon);
                 return py::dict("issued_tick"_a = d.tick(), "horizon_s"_a = horizon,
                                 "rain_low_mm_h"_a = range[0], "rain_high_mm_h"_a = range[1]);
             })
        .def("race_control",
             [](const Dynamics &d) {
                 const auto &rc = d.direction();
                 py::dict flags;
                 py::list hazards;
                 for (const auto &c : d.cars())
                     flags[py::str(c.spec.id)] = c.state.sport.flag;
                 for (const auto &h : rc.hazards)
                     hazards.append(py::dict("entry"_a = h.entry, "station_m"_a = h.station,
                                             "offset_m"_a = h.offset, "recovery"_a = h.recovery));
                 return py::dict("tick"_a = d.tick(), "mode"_a = int(rc.mode), "since"_a = rc.since,
                                 "flags"_a = flags, "hazards"_a = hazards, "train"_a = rc.train,
                                 "gathered"_a = rc.gathered,
                                 "safety_car"_a =
                                     py::dict("station_m"_a = rc.safety_car.s,
                                              "pit"_a = (rc.safety_car.road == Road::pit),
                                              "speed_m_s"_a = rc.speed));
             })
        .def("review", &Dynamics::review)
        .def("classification", [](const Dynamics &d) {
            py::list rows;
            for (const auto &r : d.classification())
                rows.append(py::dict(
                    "entry"_a = r.entry, "place"_a = r.place, "status"_a = r.status,
                    "laps"_a = r.laps, "elapsed_s"_a = r.elapsed, "penalty_s"_a = r.penalty,
                    "adjusted_s"_a = r.elapsed + r.penalty, "class_place"_a = r.class_place));
            return rows;
        });
}
} // namespace race

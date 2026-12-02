#include "weather.hpp"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace race {
namespace {
bool within(double v, double lo, double hi) { return v >= lo && v <= hi; }
} // namespace
double Film::adhesion() const {
    // Smooth deposited rubber increases dry adhesion, but seals the asphalt texture.
    return 1 + rubber * (.13 - .47 * water / (.35 + water));
}
Pavement::Pavement(const Track &track, const Weather &weather, double air, double asphalt,
                   double water)
    : weather_(weather), air_(air), asphalt_(asphalt),
      wind_(std::hypot(weather.wind_x, weather.wind_y)),
      circuit_(track.ribbon(Road::circuit).length()), pit_(track.ribbon(Road::pit).length()),
      circuit_rows_(size_t(std::ceil(circuit_ / 25.))) {
    if (!within(wind_, 0, 60) || weather.fronts.size() > 128)
        throw std::invalid_argument("invalid weather field");
    for (const auto &f : weather.fronts)
        if (!within(f.start_s, 0, 2e9) || !within(f.end_s, f.start_s + .02, 2e9) ||
            !within(f.centre, 0, 1) || !within(f.radius, .001, 2) ||
            !within(f.drift_m_s, -75, 75) || !within(f.rate, 0, 360))
            throw std::invalid_argument("invalid precipitation front");
    for (auto road : {Road::circuit, Road::pit}) {
        const auto &r = track.ribbon(road);
        size_t count = size_t(std::ceil(r.length() / 25.));
        double span = r.length() / count;
        for (size_t i = 0; i < count; ++i) {
            double s = (i + .5) * span;
            auto f = r.frame(s);
            double depression = .5 * (r.frame(std::max(0., s - span)).point.z +
                                      r.frame(std::min(r.length(), s + span)).point.z) -
                                f.point.z;
            double station =
                road == Road::circuit
                    ? s
                    : track.entry() +
                          s / pit_ * std::fmod(track.exit() - track.entry() + circuit_, circuit_);
            rows_.push_back({f.section.left, f.section.right, f.section.crossfall, f.grade,
                             std::clamp(depression, 0., 1.), std::fmod(station / circuit_, 1.)});
            strips_.emplace_back().fill({water, 0, asphalt});
            stations_.push_back({0, 0, air});
        }
    }
}
size_t Pavement::row(Cursor c) const {
    if (c.road == Road::pit)
        return circuit_rows_ +
               std::min(strips_.size() - circuit_rows_ - 1,
                        size_t(std::clamp(c.s / pit_, 0., 1.) * (strips_.size() - circuit_rows_)));
    double fraction = c.s / circuit_;
    return std::min(circuit_rows_ - 1, size_t((fraction - std::floor(fraction)) * circuit_rows_));
}
double Pavement::lane(size_t i, double d) const {
    return std::clamp((d + rows_[i].right) / (rows_[i].left + rows_[i].right) * lanes - .5, 0.,
                      double(lanes - 1));
}
Film Pavement::sample(Cursor c, double d) const {
    auto i = row(c);
    double x = lane(i, d);
    auto j = size_t(x);
    auto a = strips_[i][j], b = strips_[i][std::min(j + 1, size_t(lanes - 1))];
    return {std::lerp(a.water, b.water, x - j), std::lerp(a.rubber, b.rubber, x - j),
            std::lerp(a.temperature, b.temperature, x - j)};
}
StationWeather Pavement::sky(Cursor c) const { return stations_[row(c)]; }
bool Pavement::flooded() const {
    // At least one complete cross-section must be unsafe, including a usable
    // corridor on either side of the usual racing line.
    for (size_t i = 0; i < circuit_rows_; ++i)
        if (std::all_of(strips_[i].begin(), strips_[i].end(),
                        [](const Film &f) { return f.water >= 8.; }))
            return true;
    return false;
}
void Pavement::evolve(double time) {
    std::vector<std::array<double, lanes>> longitudinal(rows_.size());
    for (size_t i = 0; i < rows_.size(); ++i) {
        const auto &r = rows_[i];
        auto &sky = stations_[i];
        double rain = 0;
        for (const auto &f : weather_.fronts) {
            if (time < f.start_s || time >= f.end_s)
                continue;
            double x =
                std::abs(std::remainder(
                    r.fraction - f.centre - (time - f.start_s) * f.drift_m_s / circuit_, 1.)) /
                f.radius;
            rain += f.rate * std::max(0., 1. - x * x);
        }
        sky.previous_rain = sky.rain;
        sky.rain = std::min(rain, 360.);
        sky.air += (air_ - std::min(6., rain * .12) - sky.air) / 120.;
        std::array<double, lanes> flow{};
        for (int j = 0; j < lanes; ++j) {
            auto &c = strips_[i][j];
            c.water += sky.rain / 3600.;
            double downhill = r.slope + .012 * (1. - 2. * j / (lanes - 1)); // crowned pavement
            int neighbour = j + (downhill > 0 ? -1 : 1);
            double retention = .04 + .55 * r.depression;
            double runoff =
                std::max(0., c.water - retention) * std::min(.2, std::abs(downhill) * .6);
            // Route the longitudinal fraction downhill. The circuit has a periodic
            // seam; water leaving the open pit ribbon goes to the pit drain.
            double stream =
                std::max(0., c.water - retention) * std::min(.12, std::abs(r.grade) * .4);
            size_t begin = i < circuit_rows_ ? 0 : circuit_rows_,
                   end = i < circuit_rows_ ? circuit_rows_ : rows_.size();
            size_t next =
                r.grade > 0 ? (i == begin ? end - 1 : i - 1) : (i + 1 == end ? begin : i + 1);
            if (begin == 0 || (r.grade > 0 ? i > begin : i + 1 < end))
                longitudinal[next][j] += stream;
            longitudinal[i][j] -= stream;
            flow[j] -= runoff;
            if (neighbour >= 0 && neighbour < lanes)
                flow[neighbour] += runoff;
            double evaporation =
                (.00006 + .000006 * std::max(0., c.temperature) + .000015 * wind_) /
                (1. + sky.rain);
            c.water =
                std::max(0., c.water - evaporation - c.water * .0009 / (1. + 8 * r.depression));
            c.temperature +=
                (asphalt_ + sky.air - air_ - std::min(12., c.water * 4.) - c.temperature) *
                (.001 + std::min(.02, sky.rain * .0002));
            c.rubber *= 1. - std::min(.001, sky.rain * .000002);
        }
        for (int j = 0; j < lanes; ++j)
            strips_[i][j].water = std::clamp(strips_[i][j].water + flow[j], 0., 100.);
    }
    for (size_t i = 0; i < rows_.size(); ++i)
        for (int j = 0; j < lanes; ++j)
            strips_[i][j].water = std::clamp(strips_[i][j].water + longitudinal[i][j], 0., 100.);
}
void Pavement::passage(Cursor c, double d, double width, double metres, double slip) {
    if (metres <= 0.)
        return;
    auto i = row(c);
    if (d - width * .5 > rows_[i].left || d + width * .5 < -rows_[i].right)
        return;
    for (int side : {-1, 1}) {
        int j = int(std::round(lane(i, d + side * .41 * width)));
        auto &film = strips_[i][j];
        double cleared = film.water * std::min(.18, .008 * metres);
        film.water -= cleared;
        int adjacent = j + side;
        if (adjacent >= 0 && adjacent < lanes)
            strips_[i][adjacent].water = std::min(100., strips_[i][adjacent].water + .65 * cleared);
        film.rubber =
            std::min(1., film.rubber + metres * (.00006 + .0002 * slip) / (1. + film.water));
    }
}
std::array<double, 2> Pavement::forecast(Cursor c, double horizon) const {
    if (!within(horizon, 0, 3600))
        throw std::invalid_argument("invalid forecast horizon");
    auto obs = sky(c);
    double estimate = obs.rain + (obs.rain - obs.previous_rain) * std::min(horizon, 30.);
    double spread = 1. + horizon * .035 + .15 * obs.rain;
    return {std::clamp(estimate - spread, 0., 360.), std::clamp(estimate + spread, 0., 360.)};
}
void Pavement::restore(std::vector<Strip> strips, std::vector<StationWeather> stations) {
    if (strips.size() != rows_.size() || stations.size() != rows_.size())
        throw std::invalid_argument("surface checkpoint shape mismatch");
    for (const auto &s : stations)
        if (!within(s.rain, 0, 360) || !within(s.previous_rain, 0, 360) || !within(s.air, -50, 60))
            throw std::invalid_argument("invalid weather observation");
    for (const auto &strip : strips)
        for (const auto &c : strip)
            if (!within(c.water, 0, 100) || !within(c.rubber, 0, 1) ||
                !within(c.temperature, -65, 90))
                throw std::invalid_argument("invalid surface cell");
    strips_ = std::move(strips);
    stations_ = std::move(stations);
}
} // namespace race

#pragma once
#include "space.hpp"

namespace race {
// All fractions are circuit station / length. Rain rate is mm/hour.
struct RainFront {
    double start_s{}, end_s{}, centre{}, radius{}, drift_m_s{}, rate{};
};
struct Weather {
    std::vector<RainFront> fronts;
    double wind_x{}, wind_y{};
};
struct Film {
    double water{}, rubber{}, temperature{};
    double adhesion() const;
};
struct StationWeather {
    double rain{}, previous_rain{}, air{};
};
class Pavement {
  public:
    static constexpr int lanes = 9;
    using Strip = std::array<Film, lanes>;
    Pavement(const Track &track, const Weather &weather, double air, double asphalt, double water);
    void evolve(double time);
    void passage(Cursor cursor, double offset, double width, double metres, double slip);
    Film sample(Cursor cursor, double offset) const;
    StationWeather sky(Cursor cursor) const;
    bool flooded() const;
    std::array<double, 2> forecast(Cursor cursor, double horizon_s) const;
    auto &strips() const { return strips_; }
    auto &stations() const { return stations_; }
    void restore(std::vector<Strip> strips, std::vector<StationWeather> stations);

  private:
    struct Row {
        double left, right, slope, grade, depression, fraction;
    };
    const Weather weather_;
    double air_, asphalt_, wind_, circuit_, pit_;
    size_t circuit_rows_;
    std::vector<Row> rows_;
    std::vector<Strip> strips_;
    std::vector<StationWeather> stations_;
    size_t row(Cursor cursor) const;
    double lane(size_t row, double offset) const;
};
} // namespace race

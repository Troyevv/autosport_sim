#pragma once
#include "contact.hpp"
#include "weather.hpp"
#include "sport.hpp"
#include "driver.hpp"
#include <array>
#include <map>
#include <memory>
#include <tuple>

namespace race {
inline constexpr double dt = .02, gravity = 9.80665, air_density = 1.225;
enum Slot {
    chassis,
    cooling,
    engine,
    brakes,
    wing,
    floor_panel,
    suspension,
    transmission,
    tyre_set,
    slot_count
};
inline constexpr std::array<const char *, slot_count> slots{"chassis",    "cooling",      "engine",
                                                            "brakes",     "rear-wing",    "floor",
                                                            "suspension", "transmission", "tyre"};
struct Part {
    double distance{}, temperature{}, wear{}, damage{}, hazard_left{};
    bool failed{}, diagnosed{};
};
struct Fit {
    std::string serial;
    double life{};
    Part initial;
    int defect{}; // 1 individual serial, 2 manufacturing batch
};
struct ServiceRequest {
    bool box{}, repair{};
    std::string tyres, driver;
    double fuel{}, wing{}, bias{};
    bool garage{};
    double cooling{};
};
struct Tyre {
    double surface{}, core{}, wear{}, degradation{}, grain{}, blister{}, flat{};
    int cycles{};
    bool hot{}, punctured{};
};
struct Compound {
    std::string serial;
    double grip, wear, drain, shift, tread;
    Part initial;
    std::array<Tyre, 4> wheels;
    int defect{};
};
struct ServiceConfig {
    std::array<Fit, slot_count> fitted;
    std::string team;
    std::vector<Driver> drivers;
    std::vector<Compound> sets;
    double bay{}, offset{}, limit{}, tank{}, fuel_rate{}, wheel_time{}, handover{};
    double skill{}, precision{}, cohesion{}, fatigue{};
    int fitting_start{}, fitting_end{};
    bool allowed{}, serial_fuel{}, setup_work{}, garage_access{}, timed_qualifying{}, practice_traffic{};
};
enum class Phase { track, requested, inbound, working, release, outbound, stranded, garage };
struct Stop {
    Phase phase{};
    ServiceRequest jobs;
    std::int64_t ready{}, entered{}, started{}, end{};
    std::int64_t fuel_from{}, fuel_until{}, wheels_at{}, repair_at{}, driver_at{};
    double fuel_added{}, reference_s{}, service_s{}, queue_s{}, crew_fatigue{};
    double entry_time{}, clean_entry = -1., clean_transit = -1.;
    bool waiting{}, unsafe{}, measured_reference{};
    int mounted{}, driver{};
    std::uint64_t rng = 1;
};
struct Spec {
    std::string id;
    double length, width, height, wheelbase, cg_height, front_weight, driver_mass;
    double dry_mass, power_kw, torque_nm, heat_kw, bsfc, flow_kg_s;
    double radiator_kw, inlet, radiator_inlet, base_drag, front_area, wing_area, wing_drag,
        floor_area;
    double spring_rate, tyre_rate, static_mm, design_mm, brake_nm, radius, mu;
    double efficiency, input_nm, first_ratio, top_ratio, final_drive, redline, shift_s, gear_heat;
    int gears;
    double motor_kw, battery_kj, deploy_floor, lap_deploy_kj, lap_regen_kj;
    double low_c, high_c, wear_rate, warmup_kj, max_load, water_flow;
    double wing, ride_mm, spring, antiroll, differential, bias, cooling;
    double compound_grip, compound_wear, compound_drain, tread_mm;
    std::array<double, 4> cold_kpa;
    bool abs, drs, kart;
    Driver driver;
    ServiceConfig service;
};
struct Conditions {
    double ambient, track_c, water_mm;
    bool drs_enabled, unrestricted_drs;
    std::vector<std::array<double, 2>> zones; // fractional start/end pairs
    std::vector<double> sectors;
    std::uint64_t seed{};
    bool race_start = false, formation = false;
    std::array<double, 2> pit_apron{};
    std::vector<std::array<double, 2>> barrier_zones;
    Weather weather;
    SportingRules rules;
    const Pavement *pavement{};
};

struct Start {
    double s, d, v, fuel, energy, heading;
    std::array<Tyre, 4> tyres;
    int pit_release_tick = -1;
    double coolant = -273.15;
};
struct Control {
    bool automatic = true;
    double clutch = 1;
    bool ignition = true;
    bool reverse = false;
    bool push = false; // driver pushing a stalled direct-drive kart
    double throttle{}, brake{}, steer{}, deploy = 1, preference = 0;
    bool drs = true;
    int flag = 0; // 0 green, 1 neutralised, 2 approach pit entry
    ServiceRequest service;
    double load_limit = 1.;
    int gear = 0; // zero selects the automatic shift controller
};
struct Order {
    std::int64_t tick;
    std::string entry;
    Control command;
};
struct State {
    SportingState sport;
    double fitted_wing{}, fitted_bias{}, fitted_cooling{};
    Cursor cursor;
    double d{}, v{}, lateral_v{}, heading{}, fuel{}, energy{}, coolant{}, ax{}, ay{}, shift_left{};
    double used_kj{}, recovered_kj{}, distance{}, last_gate = -1;
    std::int64_t completed_laps{}, last_gate_index{};
    int gear = 1;
    bool contacted{}, reversing{};
    std::vector<double> detection_time, split_times;
    std::vector<int> eligible;
    std::vector<std::string> contact_peers;
    std::array<Tyre, 4> tyres;
    Control command;
    Mind mind;
    Stop stop;
    std::array<Part, slot_count> parts;
    bool retired{};
    std::uint64_t technical_sequence{};
    std::map<int, std::array<Tyre, 4>> removed;
    std::map<int, Part> removed_parts;
    std::map<int, Mind> resting;
};
struct Forces {
    double drag, lift, front_fraction, airflow;
};
struct Wheel {
    double load, pressure, mu, fx, fy, lock, slip_power;
};
struct Reading {
    double friction_brake_kw{}, launch_bound_n{}, escape_resistance_n{};
    double water{}, rubber{}, asphalt{}, air{}, rain{};
    double rpm{}, power{}, electric_kw{}, drag{}, lift{}, airflow{}, wake{}, ax{}, ay{};
    double throttle{}, brake{}, steer{}, drs{}, front_aero{}, shift{}, wheelspin{}, clutch = 1,
                                                                                    push_force{};
    std::array<Wheel, 4> wheels{};
};
struct Event {
    std::string kind, entry, other;
    double time, elapsed;
    std::int64_t lap;
    std::vector<double> split_times;
    int position{};
    std::string slot, cause;
    std::map<std::string, double> measures;
    int driver{}, mounted{};
    std::uint64_t sequence{};
};
using Sample = std::vector<double>;
struct Batch {
    std::map<std::string, std::vector<Sample>> rows;
    std::vector<Event> events;
};
struct LinePoint {
    double d, ds, curvature, grade, crossfall, roughness;
};
using Candidates = std::vector<std::vector<LinePoint>>;
using GeometryCache =
    std::map<std::tuple<bool, double, double, double>, std::shared_ptr<const Candidates>>;
struct Profile {
    std::shared_ptr<const Candidates> candidates;
    std::vector<double> offset, speed, curvature, tangent, acceleration;
    double step{};
    int grip_bin = -1, mass_bin = -1;
};
struct Vehicle {
    Spec spec;
    State state;
    Profile profile;
    Reading reading;
    std::vector<double> ratios;
    double grid_offset, grid_station;
    Frame frame; // ribbon frame at the current centre, derived from cursor and d
    std::shared_ptr<const Spec> nominal;
    std::uint64_t seed{};
    std::array<int, slot_count> health_bins{};
    double merge_pit{}, merge_main{}; // start of the shared pavement, derived from the ribbons
    std::vector<Profile> recent_profiles;
    bool counted_lap{};               // crossing confirmed during this integration step
    int grid_lap = 0;                 // initial epoch for a grid straddling the timing line
};
void init_service(Vehicle &car, const Conditions &env);
void reserve_next_failure(State &s, Slot slot);
void apply_condition(Vehicle &car);
void cool_removed_sets(Vehicle &car, const Conditions &env);
void update_parts(Vehicle &car, double travel, const Conditions &env, double time, Batch &batch);
void impact_damage(Vehicle &car, Vec normal, double delta_v, double time, Batch &batch,
                   const std::string &other, const char *cause = "contact");
void barrier_contact(Vehicle &car, const Track &track, const Frame &before, double initial_d,
                     double initial_heading, double time, Batch &batch);
void emergency_service(Vehicle &car, const std::vector<Vehicle> &field, double water,
                       bool weather_stops, std::int64_t tick, Batch &batch);
void validate_jobs(const Vehicle &car, const ServiceRequest &req);
void request_stop(Vehicle &car, const ServiceRequest &req, std::int64_t tick, Batch &batch,
                  const std::vector<Vehicle> &field);
Control pit_control(const Track &track, Vehicle &car, const std::vector<Vehicle> &field,
                    Control input, std::int64_t tick, Batch &batch);
void cancel_retired_stop(State &s, std::int64_t tick);
void pit_progress(const Track &track, Vehicle &car, Cursor from, std::int64_t tick, Batch &batch);
double race_station(const Track &track, Cursor position);
void validate_service(const Vehicle &car, const State &s, std::int64_t tick);
Forces aerodynamics(const Spec &p, double v, double wake, bool drs, double roughness);
double tyre_mu(const Spec &p, const Tyre &t, double load, double pressure, double water,
               double speed);
double pressure_kpa(const Spec &p, const Tyre &t, size_t corner);
void plan(const Track &track, Vehicle &car, const Conditions &env, GeometryCache &cache);
void initialise_driver(Vehicle &car, const Conditions &env);
void think(const Track &track, const Conditions &env, std::vector<Vehicle> &field, size_t index,
           std::int64_t tick, Batch &batch);
void finish_attack(Vehicle &car, const std::vector<Vehicle> &field, double length,
                   std::int64_t tick, Batch &batch);
Control control(const Track &track, const Vehicle &car, double gap, double leader_v);
void integrate(const Track &track, Vehicle &car, const Conditions &env, double wake, bool drs,
               Control input, double seconds = dt);
void record_clean_times(Vehicle &, bool legal, double from, double to, double length,
                        std::int64_t tick);
void compare_clean_passage(const Vehicle &, double end, double length,
                           std::map<std::string, double> &evidence);

class Dynamics {
  public:
    Dynamics(const Track &track, Conditions conditions,
             std::vector<std::pair<Spec, Start>> entries);
    void enqueue(std::vector<Order> orders);
    Batch advance(int ticks, int stride);
    std::int64_t tick() const { return tick_; }
    const auto &cars() const { return cars_; }
    const auto &orders() const { return orders_; }
    const auto &pavement() const { return pavement_; }
    double race_clock(double wall) const {
        return wall - (env_.rules.suspend_clock ? direction_.suspended_s : 0.);
    }
    const auto &direction() const { return direction_; }
    void restore_world(std::vector<Pavement::Strip>, std::vector<StationWeather>, RaceControl);
    std::vector<Classification> classification() const;
    void inherit_surface(const Dynamics &previous, double start_offset_s);
    void review(int case_id, const std::string &entry);
    void restore(std::int64_t tick, std::vector<State> states, std::vector<Order> queue);

  private:
    const Track &track_;
    Conditions env_;
    Pavement pavement_;
    RaceControl direction_;
    std::vector<size_t> open_cases_;
    std::vector<Vehicle> cars_;
    void direct(Batch &batch);
    void officiate(size_t first, Batch &batch, const std::vector<size_t> &order);
    void obey(Vehicle &car, Control &input) const;
    double progress(const Vehicle &car) const;
    void investigate(const Vehicle &car, std::string other, std::string reason,
                     std::map<std::string, double> evidence, Batch &batch);
    void decide_cases(Batch &batch);
    void investigate_contact(Vehicle &, Vehicle &, const std::map<std::string, double> &, Batch &);
    std::map<std::string, std::vector<size_t>> crews_;
    GeometryCache geometry_;
    std::vector<Order> orders_;
    std::int64_t tick_ = 0;
    void step(Batch &batch);
};
} // namespace race

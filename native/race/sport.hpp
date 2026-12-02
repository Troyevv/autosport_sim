#pragma once
#include "space.hpp"
#include <map>

namespace race {
enum class Neutral { green, virtual_car, deploying, train, returning, red, restarting };
enum class Remedy { none, warning, give_back, time, drive_through, stop_go, exclusion };
enum class Verdict { investigating, ordered, served, reviewed };
struct SportingRules {
    bool active{}, sc{}, vsc{}, review{}, full_course_yellow{}, must_finish{}, extra_lap{},
        pit_drive_through{};
    double classified_fraction{};
    int deadline_laps{3};
    double time_s{5}, drive_conversion{20}, stop_conversion{30}, hold_s{10}, caution_speed{22};
    bool suspend_clock{true}, previous_lap_countback{};
    double max_suspension_s{}, max_elapsed_s{};
    int distance_laps{};
    double duration_s{};
};
struct Case {
    int id{};
    std::string entry, other, reason;
    std::map<std::string, double> evidence;
    std::int64_t opened{}, decided{}, due_lap{}, yield_paused{};
    Remedy remedy{};
    Verdict status{};
    bool reconsidered{}, review_pending{};
};
struct Hazard {
    std::string entry;
    double station{}, offset{};
    std::int64_t cleared_at{};
    bool recovery{}, obstructs{};
};
struct RaceControl {
    Neutral mode{};
    std::int64_t since{}, resume_at{};
    Cursor safety_car{Road::pit, 0, 0};
    double speed{};
    bool gathered{}, flooded{}, rolling_restart{}, ended_under_red{};
    std::vector<std::string> restart_order;
    std::vector<std::string> train;
    std::vector<Hazard> hazards;
    std::vector<Case> cases;
    std::int64_t final_lap{};
    double countback_before{-1};
    double chequered{-1}, suspended_s{};
};
struct Approach {
    std::int64_t tick{-1};
    double progress{}, offset{}, speed{};
    bool on_track{};
    double yaw{}, lateral_v{}, brake{};
    bool disturbed{};
};
struct SportingState {
    Approach previous, recent;
    bool removed{}, excluded{}, outside{}, pit_fast{}, delta_fast{}, had_delta{}, hold_complete{};
    int flag{}, limits{}, serving{};
    Remedy service_kind{};
    double hold_s{};
    double delta{}, outside_at{}, outside_rank{}, finish{-1};
    double legal_path_lower_m{}, excursion_driven_m{};
    std::int64_t left_tick{};
    std::int64_t hold_until{}, finish_laps{}, released_at{-1000};
    std::int64_t stranded_since{-1};
    double stranded_distance{}, start_progress{};
    // Credited lap, wall timestamp and official clock, oldest first.
    std::vector<std::array<double, 3>> passages;
    bool pit_restart_hold{}, awaiting_pit_exit{};
    double suspended_progress{}, lap_suspension_s{};
    // Last unbroken, legal passage through each 10 m timing interval:
    // start, end, entry speed, water depth, tyre-set index, lap epoch.
    std::map<int, std::array<double, 6>> clean_times;
    // Timed-session driver notes, indexed by 50 m transponder interval.
    // Zero denotes an interval without a reported unforced excursion.
    std::vector<double> corner_entry_speeds;
    std::int64_t timing_gate{-1};
    double gate_time{}, gate_speed{}, gate_water{}, departure_speed{}, departure_water{};
    bool excursion_compromised{}, forced_excursion{};
    std::int64_t forced_off_until{}, last_impact_tick{-1000};
    std::string outside_peer;
};
struct Classification {
    std::string entry, status;
    int place{};
    std::int64_t laps{};
    double elapsed{}, penalty{};
    int class_place{};
};
} // namespace race

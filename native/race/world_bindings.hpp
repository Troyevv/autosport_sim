#pragma once
#include "dynamics.hpp"
#include <pybind11/pybind11.h>
namespace race {
void configure_world(Conditions &, const pybind11::dict &);
pybind11::dict world_checkpoint(const Dynamics &);
void load_world(Dynamics &, const pybind11::dict &, int);
pybind11::dict sporting_state(const SportingState &);
SportingState load_sport(const pybind11::dict &, int);
void world_methods(pybind11::class_<Dynamics> &);
} // namespace race

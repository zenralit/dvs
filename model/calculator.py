"""High-level calculation pipeline for the engine prototype."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from model.fatigue import basquin_life, goodman_amplitude, operating_time
from model.geometry import Geometry
from model.stress import estimate_stress
from model.thermodynamics import CycleResult, calculate_cycle


@dataclass
class CalculationInput:
    geometry: Geometry
    rpm: float
    initial_pressure: float
    initial_temperature: float
    volumetric_efficiency: float
    lambda_value: float
    fuel: dict
    material: dict
    piston_mass: float
    pin_mass: float
    rod_mass: float
    rod_factor: float
    combustion_start: float
    combustion_duration: float
    wiebe_a: float
    wiebe_m: float
    wall_heat_loss: float
    combustion_efficiency: float = 0.9
    crankcase_pressure: float = 101325.0


@dataclass
class CalculationResult:
    result: object
    fuel_mass: float
    released_energy: float
    displacement: float
    pressure_max: float
    temperature_max: float
    gas_force_max: float
    inertial_force_max: float
    rod_force_max: float
    side_force_max: float
    stress_max: float
    thermal_stress_max: float | None
    fatigue_amplitude: float
    fatigue_life: float
    operating_time_seconds: float


def _calculate_cycle(
    input_data: CalculationInput,
    fuel_mass: float,
    angular_step_degrees: float,
) -> CycleResult:
    fuel = input_data.fuel
    return calculate_cycle(
        geometry=input_data.geometry,
        rpm=input_data.rpm,
        initial_pressure=input_data.initial_pressure,
        initial_temperature=input_data.initial_temperature,
        fuel_mass=fuel_mass,
        fuel_lhv=fuel["LHV"],
        gamma=fuel["gamma"],
        gas_constant=fuel["R"],
        combustion_efficiency=input_data.combustion_efficiency,
        start_angle=input_data.combustion_start,
        burn_duration=input_data.combustion_duration,
        wiebe_a=input_data.wiebe_a,
        wiebe_m=input_data.wiebe_m,
        wall_heat_loss=input_data.wall_heat_loss,
        crankcase_pressure=input_data.crankcase_pressure,
        mass_rec=(
            input_data.piston_mass
            + input_data.pin_mass
            + input_data.rod_factor * input_data.rod_mass
        ),
        angular_step_degrees=angular_step_degrees,
    )


def calculate(input_data: CalculationInput) -> CalculationResult:
    """Run the complete geometry-to-fatigue pipeline in SI units."""
    geometry = input_data.geometry
    fuel = input_data.fuel
    material = input_data.material
    air_mass = 1.225 * geometry.displacement * input_data.volumetric_efficiency
    fuel_mass = air_mass / (input_data.lambda_value * fuel["AFR_st"])
    released_energy = (
        fuel_mass * fuel["LHV"] * input_data.combustion_efficiency
    )
    cycle = _calculate_cycle(input_data, fuel_mass, angular_step_degrees=0.125)
    coarse_cycle = _calculate_cycle(
        input_data, fuel_mass, angular_step_degrees=0.25
    )
    epsilon_0 = 1e-12
    coarse_outputs = (
        float(np.max(coarse_cycle.pressure)),
        float(np.max(coarse_cycle.temperature)),
        float(np.max(np.abs(coarse_cycle.rod_force))),
    )
    fine_outputs = (
        float(np.max(cycle.pressure)),
        float(np.max(cycle.temperature)),
        float(np.max(np.abs(cycle.rod_force))),
    )
    cycle.verification_residuals.r_num = max(
        abs(coarse - fine) / max(abs(fine), epsilon_0)
        for coarse, fine in zip(coarse_outputs, fine_outputs)
    )

    # Gas temperature is not a piston temperature field, so thermal stress is unavailable.
    thermal_component = np.zeros_like(cycle.rod_force)
    stress, _ = estimate_stress(
        cycle.rod_force,
        geometry.area,
        2.0,
        thermal_component,
    )
    cycle.stress = stress
    cycle.thermal_stress = thermal_component

    mean_stress, amplitude, _ = goodman_amplitude(
        float(np.max(stress - thermal_component)),
        float(np.min(stress - thermal_component)),
        material["fatigue_strength"],
        material["ultimate_strength"],
    )
    goodman_factor = 1.0 - mean_stress / material["ultimate_strength"]
    if goodman_factor <= 0.0:
        fatigue_life = 0.0
    else:
        corrected_amplitude = amplitude / goodman_factor
        fatigue_life = basquin_life(
            corrected_amplitude,
            material["sigma_f_prime"],
            material["b"],
        )

    return CalculationResult(
        result=cycle,
        fuel_mass=fuel_mass,
        released_energy=released_energy,
        displacement=geometry.displacement,
        pressure_max=float(np.max(cycle.pressure)),
        temperature_max=float(np.max(cycle.temperature)),
        gas_force_max=float(np.max(np.abs(cycle.gas_force))),
        inertial_force_max=float(np.max(np.abs(cycle.inertial_force))),
        rod_force_max=float(np.max(np.abs(cycle.rod_force))),
        side_force_max=float(np.max(np.abs(cycle.side_force))),
        stress_max=float(np.max(np.abs(stress))),
        thermal_stress_max=None,
        fatigue_amplitude=float(amplitude),
        fatigue_life=float(fatigue_life),
        operating_time_seconds=operating_time(fatigue_life, input_data.rpm),
    )

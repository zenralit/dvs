"""One-zone thermodynamic calculation with a simplified first-law balance."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.integrate import solve_ivp, trapezoid

from model.combustion import heat_release_rate, total_heat_release
from model.forces import force_from_pressure, rod_and_side_forces
from model.geometry import Geometry


@dataclass
class VerificationResiduals:
    r_kin: float
    r_comb: float
    r_therm: float
    r_eos: float
    r_num: float | None = None

    @property
    def consistency_index(self) -> float | None:
        if self.r_num is None:
            return None
        values = np.asarray(
            [self.r_kin, self.r_comb, self.r_therm, self.r_eos, self.r_num]
        )
        return float(np.sqrt(np.mean(values**2)))


@dataclass
class CycleResult:
    crank_angle: np.ndarray
    volume: np.ndarray
    piston_position: np.ndarray
    piston_velocity: np.ndarray
    piston_acceleration: np.ndarray
    pressure: np.ndarray
    temperature: np.ndarray
    heat_release: np.ndarray
    heat_release_rate: np.ndarray
    gas_force: np.ndarray
    inertial_force: np.ndarray
    total_force: np.ndarray
    rod_force: np.ndarray
    side_force: np.ndarray
    stress: np.ndarray
    thermal_stress: np.ndarray
    fatigue_amplitude: float
    fatigue_life: float
    verification_residuals: VerificationResiduals


def calculate_cycle(
    geometry: Geometry,
    rpm: float,
    initial_pressure: float,
    initial_temperature: float,
    fuel_mass: float,
    fuel_lhv: float,
    gamma: float,
    gas_constant: float,
    combustion_efficiency: float,
    start_angle: float,
    burn_duration: float,
    wiebe_a: float,
    wiebe_m: float,
    wall_heat_loss: float,
    crankcase_pressure: float = 101325.0,
    mass_rec: float = 0.6,
    angular_step_degrees: float = 0.25,
) -> CycleResult:
    """Calculate a 720-degree one-zone interval initialized at bottom dead centre."""
    if not 0.0 <= combustion_efficiency <= 1.0:
        raise ValueError("Combustion efficiency must be between zero and one")
    if not 0.0 <= wall_heat_loss <= 1.0:
        raise ValueError("Wall heat-loss fraction must be between zero and one")
    if initial_pressure <= 0.0 or initial_temperature <= 0.0 or fuel_mass < 0.0:
        raise ValueError("Pressure and temperature must be positive and fuel mass nonnegative")
    if gamma <= 1.0 or gas_constant <= 0.0:
        raise ValueError("gamma must exceed one and gas constant must be positive")
    if not math.isfinite(angular_step_degrees) or angular_step_degrees <= 0.0:
        raise ValueError("Angular step must be a positive finite number")

    cycle_start = math.pi
    cycle_end = cycle_start + 4.0 * math.pi
    step_count = int(math.ceil(720.0 / angular_step_degrees))
    angles = np.linspace(cycle_start, cycle_end, step_count + 1)
    volumes = np.asarray(geometry.volume(angles), dtype=float)
    if np.any(volumes <= 0.0):
        raise ValueError("Cylinder volume became non-positive")

    gas_mass = initial_pressure * volumes[0] / (gas_constant * initial_temperature)
    total_energy = combustion_efficiency * fuel_mass * fuel_lhv
    combustion_start = math.radians(start_angle)
    combustion_duration = math.radians(burn_duration)
    heat_rate = heat_release_rate(
        angles, total_energy, combustion_start, combustion_duration, wiebe_a, wiebe_m
    )
    cumulative_heat = np.asarray(
        total_heat_release(
            angles,
            total_energy,
            combustion_start,
            combustion_duration,
            wiebe_a,
            wiebe_m,
        ),
        dtype=float,
    )

    cv = gas_constant / (gamma - 1.0)
    temperature_initial = initial_temperature

    def temperature_derivative(theta: float, temperature: float) -> float:
        """Integrated first-law balance: m cv dT/dtheta = dQ - p dV - dQ_wall."""
        volume = float(geometry.volume(theta))
        pressure = gas_mass * gas_constant * temperature / volume
        heat_input = float(np.interp(theta, angles, heat_rate))
        heat_loss = wall_heat_loss * heat_input
        volume_rate = float(geometry.volume_derivative(theta))
        return (heat_input - pressure * volume_rate - heat_loss) / (gas_mass * cv)

    angular_step = float(angles[1] - angles[0])
    solution = solve_ivp(
        lambda theta, state: [temperature_derivative(theta, float(state[0]))],
        (angles[0], cycle_end),
        [temperature_initial],
        t_eval=angles,
        method="RK45",
        max_step=angular_step,
    )
    if not solution.success:
        raise RuntimeError(f"Thermodynamic integration failed: {solution.message}")
    temperature_out = np.maximum(solution.y[0], 1.0)
    pressure_out = gas_mass * gas_constant * temperature_out / volumes

    omega = 2.0 * math.pi * rpm / 60.0
    acceleration = np.array([
        geometry.piston_acceleration(theta, rpm) for theta in angles
    ])
    piston_position = np.asarray(geometry.piston_position(angles), dtype=float)
    piston_velocity = np.asarray(
        [geometry.piston_velocity(theta, rpm) for theta in angles], dtype=float
    )
    inertial_force = -mass_rec * acceleration
    gas_force = force_from_pressure(pressure_out, geometry.area, crankcase_pressure)
    total_force = gas_force + inertial_force
    rod_force, side_force = rod_and_side_forces(total_force, geometry, angles)

    epsilon_0 = 1e-12
    numerical_acceleration = np.gradient(
        piston_velocity, angles, edge_order=2
    ) * omega
    kinematic_denominator = max(
        float(np.max(np.abs(acceleration))),
        float(np.max(np.abs(numerical_acceleration))),
        epsilon_0,
    )
    r_kin = float(
        np.max(np.abs(acceleration - numerical_acceleration))
        / kinematic_denominator
    )

    burn_start_in_cycle = max(combustion_start, float(angles[0]))
    burn_end_in_cycle = min(
        combustion_start + combustion_duration, float(angles[-1])
    )
    if burn_end_in_cycle > burn_start_in_cycle:
        burn_angles = np.unique(
            np.concatenate(
                (
                    [burn_start_in_cycle],
                    angles[
                        (angles > burn_start_in_cycle)
                        & (angles < burn_end_in_cycle)
                    ],
                    [burn_end_in_cycle],
                )
            )
        )
        burn_rate = np.asarray(
            heat_release_rate(
                burn_angles,
                total_energy,
                combustion_start,
                combustion_duration,
                wiebe_a,
                wiebe_m,
            ),
            dtype=float,
        )
        burned_energy = float(trapezoid(burn_rate, burn_angles))
    else:
        burned_energy = 0.0
    r_comb = abs(burned_energy - total_energy) / max(
        abs(total_energy), epsilon_0
    )

    temperature_derivative_values = np.gradient(
        temperature_out, angles, edge_order=2
    )
    heat_loss_values = wall_heat_loss * heat_rate
    pressure_volume_derivative = (
        pressure_out * np.asarray(geometry.volume_derivative(angles), dtype=float)
    )
    energy_left = gas_mass * cv * temperature_derivative_values
    energy_right = heat_rate - pressure_volume_derivative - heat_loss_values
    thermal_denominator = max(
        float(np.max(np.abs(energy_left))),
        float(np.max(np.abs(heat_rate))),
        epsilon_0,
    )
    r_therm = float(
        np.max(np.abs(energy_left - energy_right)) / thermal_denominator
    )
    eos_left = pressure_out * volumes
    eos_right = gas_mass * gas_constant * temperature_out
    r_eos = float(
        np.max(np.abs(eos_left - eos_right))
        / max(
            float(np.max(np.abs(eos_left))),
            float(np.max(np.abs(eos_right))),
            epsilon_0,
        )
    )

    result = CycleResult(
        crank_angle=angles,
        volume=volumes,
        piston_position=piston_position,
        piston_velocity=piston_velocity,
        piston_acceleration=acceleration,
        pressure=pressure_out,
        temperature=temperature_out,
        heat_release=cumulative_heat,
        heat_release_rate=heat_rate,
        gas_force=gas_force,
        inertial_force=inertial_force,
        total_force=total_force,
        rod_force=rod_force,
        side_force=side_force,
        stress=np.zeros_like(angles),
        thermal_stress=np.zeros_like(angles),
        fatigue_amplitude=0.0,
        fatigue_life=0.0,
        verification_residuals=VerificationResiduals(
            r_kin=r_kin,
            r_comb=r_comb,
            r_therm=r_therm,
            r_eos=r_eos,
        ),
    )
    return result

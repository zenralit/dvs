import unittest

import numpy as np
from scipy.integrate import trapezoid

from model.geometry import Geometry
from model.fatigue import basquin_life, operating_time
from model.kinematics import piston_position, piston_velocity, piston_acceleration
from model.fuel import calculate_fuel_mass, calculate_released_energy
from model.thermodynamics import calculate_cycle
from model.stress import estimate_stress
from model.combustion import heat_release_rate, total_heat_release
from model.calculator import CalculationInput, calculate
from model.data import load_fuels, load_materials


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.geometry = Geometry(diameter=80.0, stroke=80.0, rod_length=150.0, compression_ratio=10.0)

    def test_volume_at_top_dead_center(self):
        volume = self.geometry.volume(0.0)
        self.assertAlmostEqual(volume, self.geometry.cylinder_clearance, places=9)

    def test_volume_at_bottom_dead_center(self):
        volume = self.geometry.volume(np.pi)
        self.assertAlmostEqual(volume, self.geometry.cylinder_clearance + self.geometry.displacement, places=9)

    def test_geometry_requires_rod_longer_than_crank_radius(self):
        with self.assertRaises(ValueError):
            Geometry(diameter=80.0, stroke=80.0, rod_length=20.0, compression_ratio=10.0)


class KinematicsTests(unittest.TestCase):
    def test_acceleration_scales_with_rpm_squared(self):
        geometry = Geometry(diameter=80.0, stroke=80.0, rod_length=150.0, compression_ratio=10.0)
        rpm_1 = 4000.0
        rpm_2 = 8000.0
        acceleration_1 = piston_acceleration(0.5, geometry, rpm_1)
        acceleration_2 = piston_acceleration(0.5, geometry, rpm_2)
        self.assertAlmostEqual(abs(acceleration_2 / acceleration_1), 4.0, delta=0.05)


class FuelTests(unittest.TestCase):
    def test_fuel_energy_increases_with_fuel_mass(self):
        base = calculate_fuel_mass(0.001, 14.7, 1.0, 43e6)
        doubled = calculate_fuel_mass(0.002, 14.7, 1.0, 43e6)
        self.assertGreater(calculate_released_energy(doubled, 0.9), calculate_released_energy(base, 0.9))


class FatigueTests(unittest.TestCase):
    def test_basquin_life_is_half_cycle_at_fatigue_strength(self):
        self.assertAlmostEqual(basquin_life(120e6, 120e6, -0.12), 0.5)

    def test_four_stroke_operating_time_matches_cycles_per_hour(self):
        cycles = 10_000_000
        rpm = 3000
        seconds = operating_time(cycles, rpm)
        hours = seconds / 3600.0
        self.assertAlmostEqual(hours, 111.111111, places=5)
        self.assertAlmostEqual(hours, cycles / (30.0 * rpm), places=10)

    def test_mechanical_stress_preserves_load_reversal(self):
        stress, _ = estimate_stress(
            np.array([-10.0, 10.0]),
            area_eff=2.0,
            concentration_factor=2.0,
            temperature_stress=np.zeros(2),
        )
        np.testing.assert_allclose(stress, [-10.0, 10.0])


class ThermodynamicsTests(unittest.TestCase):
    def test_cycle_has_positive_pressure_and_temperature(self):
        geometry = Geometry(diameter=80.0, stroke=80.0, rod_length=150.0, compression_ratio=10.0)
        result = calculate_cycle(
            geometry=geometry,
            rpm=4000.0,
            initial_pressure=1.0e5,
            initial_temperature=300.0,
            fuel_mass=0.0007,
            fuel_lhv=43e6,
            gamma=1.35,
            gas_constant=287.0,
            combustion_efficiency=0.9,
            start_angle=350.0,
            burn_duration=32.0,
            wiebe_a=5.0,
            wiebe_m=2.0,
            wall_heat_loss=0.0,
        )
        self.assertTrue(np.all(result.pressure > 0.0))
        self.assertTrue(np.all(result.temperature > 0.0))
        self.assertTrue(np.all(np.isfinite(result.pressure)))

    def test_cycle_spans_720_degrees_and_uses_initial_pressure(self):
        geometry = Geometry(0.08, 0.08, 0.15, 10.0)
        result = calculate_cycle(
            geometry=geometry,
            rpm=4000.0,
            initial_pressure=1.2e5,
            initial_temperature=573.15,
            fuel_mass=0.0007,
            fuel_lhv=43e6,
            gamma=1.35,
            gas_constant=287.0,
            combustion_efficiency=0.9,
            start_angle=350.0,
            burn_duration=32.0,
            wiebe_a=5.0,
            wiebe_m=2.0,
            wall_heat_loss=0.0,
        )
        self.assertAlmostEqual(result.crank_angle[0], np.pi)
        self.assertAlmostEqual(result.crank_angle[-1] - result.crank_angle[0], 4.0 * np.pi)
        self.assertAlmostEqual(result.pressure[0], 1.2e5, delta=1e-8)
        self.assertEqual(len(result.crank_angle), 2881)

    def test_cycle_reports_finite_verification_residuals(self):
        geometry = Geometry(0.08, 0.08, 0.15, 10.0)
        result = calculate_cycle(
            geometry=geometry,
            rpm=4000.0,
            initial_pressure=1.0e5,
            initial_temperature=573.15,
            fuel_mass=0.0007,
            fuel_lhv=43e6,
            gamma=1.35,
            gas_constant=287.0,
            combustion_efficiency=0.9,
            start_angle=350.0,
            burn_duration=32.0,
            wiebe_a=5.0,
            wiebe_m=2.0,
            wall_heat_loss=0.0,
        )
        residuals = result.verification_residuals
        self.assertGreaterEqual(residuals.r_kin, 0.0)
        self.assertLess(residuals.r_comb, 1e-4)
        self.assertLess(residuals.r_eos, 1e-12)
        self.assertIsNone(residuals.consistency_index)


class CombustionTests(unittest.TestCase):
    def test_normalized_wiebe_releases_all_input_energy(self):
        start = np.radians(20.0)
        duration = np.radians(32.0)
        angles = np.linspace(start, start + duration, 10001)
        heat_rate = heat_release_rate(
            angles, 1200.0, start, duration, 5.0, 2.0
        )
        released = trapezoid(heat_rate, angles)
        self.assertAlmostEqual(released, 1200.0, delta=1e-5)
        self.assertAlmostEqual(
            total_heat_release(
                start + duration, 1200.0, start, duration, 5.0, 2.0
            ),
            1200.0,
        )


class CalculationPipelineTests(unittest.TestCase):
    def test_pipeline_reports_numerical_residual_and_applies_efficiency(self):
        fuel = load_fuels()["gasoline"]
        output = calculate(
            CalculationInput(
                geometry=Geometry(0.08, 0.08, 0.15, 10.0),
                rpm=4000.0,
                initial_pressure=1.0e5,
                initial_temperature=573.15,
                volumetric_efficiency=0.9,
                lambda_value=1.0,
                fuel=fuel,
                material=load_materials()["aluminium"],
                piston_mass=0.4,
                pin_mass=0.1,
                rod_mass=0.3,
                rod_factor=0.25,
                combustion_start=350.0,
                combustion_duration=32.0,
                wiebe_a=5.0,
                wiebe_m=2.0,
                wall_heat_loss=0.0,
                combustion_efficiency=0.75,
            )
        )
        self.assertAlmostEqual(
            output.released_energy,
            output.fuel_mass * fuel["LHV"] * 0.75,
        )
        self.assertIsNone(output.thermal_stress_max)
        self.assertLess(output.stress_max, 1e8)
        residuals = output.result.verification_residuals
        self.assertIsNotNone(residuals.r_num)
        self.assertIsNotNone(residuals.consistency_index)

    def test_wall_heat_loss_fraction_reduces_gas_temperature(self):
        geometry = Geometry(0.08, 0.08, 0.15, 10.0)

        def run_cycle(wall_heat_loss):
            return calculate_cycle(
                geometry=geometry,
                rpm=4000.0,
                initial_pressure=1.0e5,
                initial_temperature=300.0,
                fuel_mass=3.0e-5,
                fuel_lhv=43e6,
                gamma=1.30,
                gas_constant=287.0,
                combustion_efficiency=0.9,
                start_angle=345.0,
                burn_duration=50.0,
                wiebe_a=5.0,
                wiebe_m=2.0,
                wall_heat_loss=wall_heat_loss,
                angular_step_degrees=0.5,
            )

        adiabatic = run_cycle(0.0)
        cooled = run_cycle(0.3)
        self.assertLess(np.max(cooled.temperature), np.max(adiabatic.temperature))
        np.testing.assert_allclose(cooled.heat_release, adiabatic.heat_release)
        with self.assertRaises(ValueError):
            run_cycle(1.1)


if __name__ == "__main__":
    unittest.main()

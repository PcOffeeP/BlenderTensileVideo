"""
General elastic strain-energy budget & kinetic conservation guard for any detached rigid shards
(carbon splinters, Voronoi ceramic fragments, or degripped specimen halves).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

ShardShape = Literal["tapered_splinter", "box"]


@dataclass(frozen=True)
class ShardSpec:
    """Generic rigid shard descriptor consumed by `bullet_engine.bake_rigid_shards`."""

    shard_id: int
    release_frame: int
    origin_mm: tuple[float, float, float]
    dims_mm: tuple[float, float, float]  # (length_z, width_x, thickness_y)
    rot_euler_rad: tuple[float, float, float]
    mass_kg: float
    vel_m_s: tuple[float, float, float]
    omega_rad_s: tuple[float, float, float]
    shape: ShardShape = "tapered_splinter"
    outer_material_key: str = "cfrp"
    core_material_key: str = "cfrp_core"

    @property
    def ke_trans_J(self) -> float:
        vx, vy, vz = self.vel_m_s
        return 0.5 * self.mass_kg * (vx * vx + vy * vy + vz * vz)

    @property
    def ke_rot_J(self) -> float:
        i_approx = self.mass_kg * ((self.dims_mm[0] * 1e-3) ** 2) / 12.0
        wx, wy, wz = self.omega_rad_s
        return 0.5 * i_approx * (wx * wx + wy * wy + wz * wz)

    @property
    def ke_total_J(self) -> float:
        return self.ke_trans_J + self.ke_rot_J


def compute_releasable_strain_energy_J(
    pre_fracture_load_kN: float,
    free_length_mm: float,
    area0_mm2: float,
    effective_modulus_MPa: float,
) -> float:
    """Stored elastic strain energy U_e = F^2 * L / (2 * E_eff * A_0) in Joules (N*m)."""
    f_N = max(0.0, pre_fracture_load_kN) * 1000.0
    l_m = free_length_mm * 1e-3
    ea_N = max(1.0, effective_modulus_MPa * area0_mm2)
    return float((f_N * f_N * l_m) / (2.0 * ea_N))


def enforce_kinetic_energy_budget(
    shards: Sequence[ShardSpec],
    ke_ceiling_J: float,
) -> tuple[tuple[ShardSpec, ...], float]:
    """Scale shard linear & angular velocities uniformly whenever sum(KE) > ke_ceiling_J."""
    total_raw_ke = sum(sp.ke_total_J for sp in shards)
    vel_scale = 1.0
    if total_raw_ke > ke_ceiling_J and total_raw_ke > 1e-12:
        vel_scale = math.sqrt(0.95 * ke_ceiling_J / total_raw_ke)
    scaled = tuple(
        replace(
            sp,
            vel_m_s=(sp.vel_m_s[0] * vel_scale, sp.vel_m_s[1] * vel_scale, sp.vel_m_s[2] * vel_scale),
            omega_rad_s=(sp.omega_rad_s[0] * vel_scale, sp.omega_rad_s[1] * vel_scale, sp.omega_rad_s[2] * vel_scale),
        )
        for sp in shards
    )
    total_ke = sum(sp.ke_total_J for sp in scaled)
    assert total_ke <= ke_ceiling_J + 1e-12, f"Bullet KE {total_ke} exceeds budget {ke_ceiling_J}"
    return scaled, total_ke

"""Plan §3.1. Counts refer to unique sources, never to cuts or pair memberships."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Archetype:
    name: str
    materials: tuple[str, ...]
    main_eval: int
    train: tuple[int, int, int]  # [5,20), [20,60), [60,220]


FAMILIES = {
    "A01": Archetype("metal_ductile_neck", ("金属",), 1, (20, 35, 55)),
    "A02": Archetype("metal_brittle_snap", ("金属",), 1, (20, 25, 25)),
    "A03": Archetype("polymer_elongation_ductile", ("高分子",), 0, (15, 25, 50)),
    "A04": Archetype("polymer_brittle_strip", ("高分子",), 0, (20, 20, 20)),
    "A05": Archetype("polymer_film_grip_root", ("金属", "高分子"), 4, (25, 25, 40)),
    "A06": Archetype("composite_brittle_snap", ("复材",), 2, (20, 20, 30)),
    "A07": Archetype("composite_interface_delam", ("复材",), 2, (20, 25, 45)),
    "A08": Archetype("ceramic_brittle_snap", ("陶瓷",), 2, (25, 20, 15)),
    "A09": Archetype("partial_crack_connected", ("陶瓷", "金属"), 4, (20, 25, 45)),
    "A10": Archetype("explosive_fragmentation", ("复材", "陶瓷"), 4, (30, 35, 35)),
    "A11": Archetype("unclamped_slip_pullout", ("高分子", "金属"), 4, (20, 25, 45)),
    "A12": Archetype("post_fracture_degrip", ("高分子", "金属"), 2, (15, 20, 25)),
    "A13": Archetype("intact_load_hold", ("金属", "高分子"), 0, (10, 14, 26)),
    "A14": Archetype("video_anomaly_control", ("金属", "高分子", "陶瓷", "复材"), 4, (10, 10, 30)),
}

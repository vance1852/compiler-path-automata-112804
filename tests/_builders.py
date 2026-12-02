"""测试共用的合成场景构造器（全部使用虚构节点与道路）。"""

from __future__ import annotations

from pathlib import Path

from pathlang.model import Package


def seed_scenario() -> dict:
    """examples/scenario.json 的内存副本（与交接资料同构）。"""
    return {
        "edges": [
            ["G", "J", "Street"],
            ["G", "K", "Boardwalk"],
            ["J", "C", "Check"],
            ["K", "C", "Check"],
            ["C", "X", "Walk"],
            ["X", "OUT", "Exit"],
            ["C", "Y", "Walk"],
            ["Y", "OUT", "Exit"],
            ["G", "J", "stairs"],
        ],
        "aliases": {"C": "滨河检票", "Y": "滨河检票"},
        "changes": [
            {"rev": 2, "closed": ["X", "OUT"]},
            {"rev": 3, "added": [["K", "F", "Ferry"], ["F", "C", "Walk"]]},
        ],
        "visits": [
            {"id": "I1", "walked": ["G", "J", "C", "X"], "check_spent": True},
            {"id": "I2", "walked": ["G", "K", "C"], "check_spent": True},
        ],
        "modes": {"I1": "one_way", "I2": "can_divert"},
        "closures": [
            {"node": "X", "can_reverse": False, "applies_to": "I1"},
        ],
    }


SEED_SOURCE = """\
path pass = Gate -> (Street | Boardwalk)+ -> Check -> Walk* -> Exit
exclude stairs in accessible
once RequireCheck at Check
zone east = Street -> Ferry -> Walk
"""

SEED_NAMES = {
    "sites": {"Gate": {"node": "G"}},
    "scopes": {"accessible": {"kind": "all"}},
}


def in_memory_package(scenario: dict, source: str = SEED_SOURCE,
                      names: dict | None = None, folder: str = "<mem>") -> Package:
    return Package(
        folder=Path(folder),
        source_text=source,
        source_sha256="0" * 64,
        scenario=scenario,
        names=SEED_NAMES if names is None else names,
        manifest_verified=False,
    )


def namesake_scenario_v1() -> dict:
    """两个原本独立的入口 IN1/IN2；G1 与 G2 共用显示名「东门检票」。"""
    return {
        "edges": [
            ["IN1", "J1", "Street"],
            ["J1", "G1", "Check"],
            ["G1", "X1", "Walk"],
            ["X1", "OUT", "Exit"],
            ["IN2", "J2", "Road"],
            ["J2", "G2", "Check"],
            ["G2", "Y2", "Walk"],
            ["Y2", "OUT", "Exit"],
        ],
        "aliases": {"G1": "东门检票", "G2": "东门检票"},
        "changes": [],
        "visits": [],
    }


def namesake_scenario_v2() -> dict:
    """v2 新增把两个入口接起来的路 IN1->IN2[Street]。"""
    scn = namesake_scenario_v1()
    scn["changes"] = [
        {"rev": 2, "added": [["IN1", "IN2", "Street"]]},
    ]
    return scn


NAMESAKE_SOURCE = """\
path pass = Gate -> (Street | Road)+ -> Check -> Walk* -> Exit
"""

NAMESAKE_NAMES = {"sites": {"Gate": {"node": "IN1"}}, "scopes": {}}

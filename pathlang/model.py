"""地图、交换包与在途行程的数据模型。

身份约定（与 README 的资料约定一致）：

* 节点的真实身份是 ``node id``（如 ``C``、``Y``）。``aliases`` 里的显示名
  （如两个节点都叫“滨河检票”）只用于展示，**绝不**参与差异证明或路线匹配。
* 边的真实身份是精确有向三元组 ``(起点, 终点, 道路类)``。同一对端点之间可以
  存在多条不同道路类的平行边（如 ``G->J`` 同时有 ``Street`` 与 ``stairs``）。
* 闭路变更是精确有向边引用 ``[u, v]``（可带道路类）；按修订号累积应用。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


# ---------------------------------------------------------------------------
# 边与地图
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Edge:
    """一条精确有向边。"""

    u: str
    v: str
    cls: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.u, self.v, self.cls)

    def to_list(self) -> list[str]:
        return [self.u, self.v, self.cls]

    @classmethod
    def from_list(cls, raw: Iterable[Any]) -> "Edge":
        items = list(raw)
        if len(items) != 3:
            raise ValueError(f"边必须是 [起点, 终点, 道路类]，收到 {raw!r}")
        return cls(str(items[0]), str(items[1]), str(items[2]))

    def describe(self) -> str:
        return f"{self.u} -> {self.v} [{self.cls}]"


@dataclass(frozen=True)
class ClosureRef:
    """一条闭路引用（来自 changes[*].closed 或人工登记）。

    ``cls`` 为 None 时按精确有向端点对解析；若该端点对存在多条平行边，
    则闭路作用于全部平行边，并在报告中逐条列出。
    """

    u: str
    v: str
    cls: str | None = None
    rev: int | None = None
    citation: str = ""

    @classmethod
    def from_raw(cls, raw: Any, rev: int | None = None, citation: str = "") -> "ClosureRef":
        if isinstance(raw, dict):
            return cls(
                str(raw["u"]),
                str(raw["v"]),
                None if raw.get("class") is None else str(raw["class"]),
                rev=raw.get("rev", rev),
                citation=citation or str(raw),
            )
        items = list(raw)
        if len(items) < 2:
            raise ValueError(f"闭路引用必须是 [u, v] 或 [u, v, class]，收到 {raw!r}")
        road_cls = items[2] if len(items) > 2 and items[2] is not None else None
        return cls(str(items[0]), str(items[1]),
                   None if road_cls is None else str(road_cls),
                   rev=rev, citation=citation or json.dumps(list(raw), ensure_ascii=False))

    def matches(self, edge: Edge) -> bool:
        if edge.u != self.u or edge.v != self.v:
            return False
        return self.cls is None or self.cls == edge.cls

    def matches_endpoint_pair(self, u: str, v: str) -> bool:
        return self.u == u and self.v == v


def parse_closed_refs(raw_closed: Any, rev: int | None, citation: str) -> list[ClosureRef]:
    """解析 changes[*].closed。

    交接资料里闭路是一条精确有向边，写成扁平 ``["X", "OUT"]``；
    也兼容多条引用的写法 ``[["X","OUT"], ["A","B","Street"]]`` 或字典形式。
    """

    if raw_closed is None:
        return []
    if isinstance(raw_closed, dict):
        return [ClosureRef.from_raw(raw_closed, rev=rev, citation=citation)]
    if isinstance(raw_closed, list):
        if not raw_closed:
            return []
        # 扁平单条引用：["X", "OUT"] 或 ["X", "OUT", "Exit"]
        if all(isinstance(item, str) for item in raw_closed):
            return [ClosureRef.from_raw(raw_closed, rev=rev, citation=citation)]
        # 引用列表：[[u, v], ...] / [{...}, ...]
        return [ClosureRef.from_raw(item, rev=rev, citation=citation) for item in raw_closed]
    raise ValueError(f"无法识别的 closed 声明：{raw_closed!r}")


@dataclass
class Map:
    """某个修订版本下的合成地图快照。"""

    rev: int | None
    edges: list[Edge]                      # 当前修订仍通行的边
    history_edges: list[Edge]              # 基础+历次新增的全部边（含已闭路）
    aliases: dict[str, str]                # node id -> 显示名
    closures: list[ClosureRef]             # 当前修订已生效的闭路（带引用出处）
    changes: list[dict[str, Any]] = field(default_factory=list)
    nodes: set[str] = field(default_factory=set)

    def edge_keys(self) -> set[tuple[str, str, str]]:
        return {e.key for e in self.edges}

    def outgoing(self, node: str, *, include_closed: bool = False) -> list[Edge]:
        pool = self.history_edges if include_closed else self.edges
        return [e for e in pool if e.u == node]

    def incoming(self, node: str, *, include_closed: bool = False) -> list[Edge]:
        pool = self.history_edges if include_closed else self.edges
        return [e for e in pool if e.v == node]

    def edges_between(self, u: str, v: str, *, include_closed: bool = True) -> list[Edge]:
        pool = self.history_edges if include_closed else self.edges
        return [e for e in pool if e.u == u and e.v == v]

    def display(self, node_id: str) -> str:
        return self.aliases.get(node_id, node_id)

    def namesake_groups(self) -> dict[str, list[str]]:
        """显示名 -> 真实节点 id 列表；同名不同身份的组全部保留。"""
        groups: dict[str, list[str]] = {}
        for node_id, name in self.aliases.items():
            groups.setdefault(name, []).append(node_id)
        for ids in groups.values():
            ids.sort()
        return {name: ids for name, ids in groups.items() if len(ids) > 1}

    def fingerprint(self) -> str:
        payload = {
            "rev": self.rev,
            "edges": sorted(e.to_list() for e in self.edges),
            "history_edges": sorted(e.to_list() for e in self.history_edges),
            "aliases": dict(sorted(self.aliases.items())),
            "closures": sorted(
                [c.u, c.v, c.cls, c.rev] for c in self.closures
            ),
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()


def build_map(scenario: dict[str, Any], rev: int | None = None) -> Map:
    """按 scenario 的 edges/changes 构造指定修订的地图。

    ``rev=None`` 表示应用全部变更（最新版本）。基础边视为 rev=1 之前的底图；
    changes 按其 ``rev`` 字段累积，``rev <= 请求版本`` 的记录生效。
    """

    base = [Edge.from_list(e) for e in scenario.get("edges", [])]
    changes = list(scenario.get("changes", []))
    latest_rev = max((int(c.get("rev", 0)) for c in changes), default=0)
    target_rev = latest_rev if rev is None else int(rev)

    history: dict[tuple[str, str, str], Edge] = {e.key: e for e in base}
    active: dict[tuple[str, str, str], Edge] = {e.key: e for e in base}
    closures: list[ClosureRef] = []
    applied_changes: list[dict[str, Any]] = []

    ordered = sorted(changes, key=lambda c: int(c.get("rev", 0)))
    for change in ordered:
        crev = int(change.get("rev", 0))
        if crev > target_rev:
            continue
        applied_changes.append(change)
        citation = f"changes[rev={crev}]"
        for ref in parse_closed_refs(change.get("closed"), crev, citation):
            closures.append(ref)
            for edge in list(active.values()):
                if ref.matches(edge):
                    del active[edge.key]
        for raw_added in change.get("added", []) or []:
            edge = Edge.from_list(raw_added)
            history[edge.key] = edge
            # 新增边若恰好被同批/此前闭路引用命中，则保持关闭。
            if any(c.matches(edge) for c in closures):
                continue
            active[edge.key] = edge

    aliases = {str(k): str(v) for k, v in scenario.get("aliases", {}).items()}
    nodes: set[str] = set(aliases)
    for edge in history.values():
        nodes.add(edge.u)
        nodes.add(edge.v)

    return Map(
        rev=target_rev,
        edges=sorted(active.values(), key=lambda e: e.key),
        history_edges=sorted(history.values(), key=lambda e: e.key),
        aliases=aliases,
        closures=closures,
        changes=applied_changes,
        nodes=nodes,
    )


# ---------------------------------------------------------------------------
# 在途行程
# ---------------------------------------------------------------------------


@dataclass
class Visit:
    id: str
    walked: list[str]                 # 确认走过的有序节点
    check_spent: bool                 # 设备回执：首次验票资格是否已使用
    mode: str | None                  # one_way / can_divert / ...
    no_reverse_nodes: list[str]       # 该行程被登记为禁止折返的节点
    raw: dict[str, Any]

    @classmethod
    def from_scenario(cls, data: dict[str, Any]) -> "Visit":
        vid = str(data["id"])
        no_reverse: list[str] = []
        for rec in data.get("_closures", []) or []:
            if str(rec.get("applies_to", "")) == vid and not rec.get("can_reverse", True):
                node = str(rec["node"])
                if node not in no_reverse:
                    no_reverse.append(node)
        return cls(
            id=vid,
            walked=[str(n) for n in data.get("walked", [])],
            check_spent=bool(data.get("check_spent", False)),
            mode=data.get("mode") if isinstance(data.get("mode"), str) else None,
            no_reverse_nodes=no_reverse,
            raw=data,
        )


def load_visits(scenario: dict[str, Any]) -> list[Visit]:
    enriched = dict(scenario)
    enriched["_closures"] = scenario.get("closures", [])
    modes = scenario.get("modes", {}) or {}
    visits: list[Visit] = []
    for raw in scenario.get("visits", []) or []:
        item = dict(raw)
        if item.get("mode") is None and raw.get("id") in modes:
            item["mode"] = modes[raw["id"]]
        visits.append(Visit.from_scenario({**enriched, **item}))
    return visits


# ---------------------------------------------------------------------------
# 交换包读取（兼容 bundle.py 的字节指纹约定，另加可选名字登记 sidecar）
# ---------------------------------------------------------------------------


@dataclass
class Package:
    folder: Path
    source_text: str
    source_sha256: str
    scenario: dict[str, Any]
    names: dict[str, Any]
    manifest_verified: bool

    def map_at(self, rev: int | None = None) -> Map:
        return build_map(self.scenario, rev=rev)

    def visits(self) -> list[Visit]:
        return load_visits(self.scenario)

    def fingerprint(self) -> dict[str, str]:
        return {
            "source.txt": self.source_sha256,
            "scenario.json": hashlib.sha256(
                json.dumps(self.scenario, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest(),
        }


def _verify_manifest(folder: Path, source_bytes: bytes, scenario_bytes: bytes) -> bool:
    manifest_path = folder / "manifest.json"
    if not manifest_path.exists():
        return False
    manifest = json.loads(manifest_path.read_bytes())
    expected = manifest.get("sha256", {})
    for name, data in (("source.txt", source_bytes), ("scenario.json", scenario_bytes)):
        want = expected.get(name)
        if want is not None and hashlib.sha256(data).hexdigest() != want:
            raise ValueError(f"交换包字节不一致 {name}")
    return True


def load_package(folder: str | Path) -> Package:
    """读取一个演练交换包。

    必需：``source.txt``、``scenario.json``。若存在 ``manifest.json`` 则按
    其中的 sha256 校验两个核心文件（与 ``bundle.read_package`` 同一约定）。
    可选 ``names.json`` 是站点/作用域的显式身份登记，用于把源码里的命名
    区段（如 ``Gate``）绑定到真实节点 id；它不参与交接指纹。
    """

    root = Path(folder)
    source_bytes = (root / "source.txt").read_bytes()
    scenario_bytes = (root / "scenario.json").read_bytes()
    verified = _verify_manifest(root, source_bytes, scenario_bytes)
    source_text = source_bytes.decode("utf-8")
    scenario = json.loads(scenario_bytes.decode("utf-8"))
    names_path = root / "names.json"
    names = json.loads(names_path.read_bytes().decode("utf-8")) if names_path.exists() else {}
    return Package(
        folder=root,
        source_text=source_text,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        scenario=scenario,
        names=names if isinstance(names, dict) else {},
        manifest_verified=verified,
    )


def package_with_overlay(package: Package, overlay: dict[str, Any]) -> Package:
    """把一次现场登记（overlay）叠加到交换包上，返回新的 Package。

    overlay 是**非破坏**的：不修改交接目录里的任何字节，只在内存中合并。
    支持字段：

    * ``rev``：登记修订号（缺省取现有最大修订 +1）；
    * ``added``：新增边三元组列表；``closed``：扁平 ``[u,v]`` 或引用列表；
      二者合并为一条新的 ``changes`` 记录；
    * ``visits``：追加的在途行程；``modes``：合并的模式表；
      ``closures``：追加的逐行程禁折返登记；
    * ``source`` / ``names``：可选的新源码或名字登记（现场登记新语句时用）。
    """

    scenario = json.loads(json.dumps(package.scenario, ensure_ascii=False))
    changes = list(scenario.get("changes", []) or [])
    existing_revs = [int(c.get("rev", 0)) for c in changes]
    rev = int(overlay.get("rev") or (max(existing_revs, default=1) + 1))
    change: dict[str, Any] = {"rev": rev}
    if overlay.get("added"):
        change["added"] = overlay["added"]
    if overlay.get("closed") is not None:
        change["closed"] = overlay["closed"]
    if change.get("added") or change.get("closed") is not None:
        changes.append(change)
    scenario["changes"] = changes
    if overlay.get("visits"):
        scenario.setdefault("visits", []).extend(overlay["visits"])
    if overlay.get("modes"):
        scenario.setdefault("modes", {}).update(overlay["modes"])
    if overlay.get("closures"):
        scenario.setdefault("closures", []).extend(overlay["closures"])
    names = package.names
    if overlay.get("names"):
        names = json.loads(json.dumps(package.names, ensure_ascii=False))
        for key, value in overlay["names"].items():
            if isinstance(value, dict) and isinstance(names.get(key), dict):
                names[key].update(value)
            else:
                names[key] = value
    return Package(
        folder=package.folder,
        source_text=overlay.get("source", package.source_text),
        source_sha256=package.source_sha256,
        scenario=scenario,
        names=names,
        manifest_verified=package.manifest_verified,
    )

"""两张地图 / 两个版本的通行范围差异。

铁律：差异的身份键是节点 id 与精确有向边三元组，**不是** aliases 显示名。
当两个不同节点共用同一显示名（如合成资料里的 C 与 Y 都叫“滨河检票”）时，
按显示名做差异会把新路线错误地记到另一个同名路口上。本模块对每个同名组
给出显式告警，并提供“按显示名的朴素差异”用于测试对照。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .compiler import CompiledProgram
from .engine import Route
from .model import Edge, Map, Package, load_package


# ---------------------------------------------------------------------------
# 地图结构差异
# ---------------------------------------------------------------------------


@dataclass
class MapDelta:
    rev_a: int | None
    rev_b: int | None
    added_edges: list[Edge] = field(default_factory=list)
    removed_edges: list[Edge] = field(default_factory=list)
    added_nodes: list[str] = field(default_factory=list)
    removed_nodes: list[str] = field(default_factory=list)
    closures_between: list[dict[str, Any]] = field(default_factory=list)
    alias_changes: list[dict[str, Any]] = field(default_factory=list)
    same_name_groups_a: dict[str, list[str]] = field(default_factory=dict)
    same_name_groups_b: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rev_a": self.rev_a,
            "rev_b": self.rev_b,
            "added_edges": [e.to_list() for e in self.added_edges],
            "removed_edges": [e.to_list() for e in self.removed_edges],
            "added_nodes": self.added_nodes,
            "removed_nodes": self.removed_nodes,
            "closures_between": self.closures_between,
            "alias_changes": self.alias_changes,
            "same_name_groups_a": self.same_name_groups_a,
            "same_name_groups_b": self.same_name_groups_b,
        }


def diff_maps(map_a: Map, map_b: Map) -> MapDelta:
    active_a = {e.key: e for e in map_a.edges}
    active_b = {e.key: e for e in map_b.edges}
    delta = MapDelta(
        rev_a=map_a.rev, rev_b=map_b.rev,
        added_edges=sorted((e for k, e in active_b.items() if k not in active_a),
                           key=lambda e: e.key),
        removed_edges=sorted((e for k, e in active_a.items() if k not in active_b),
                             key=lambda e: e.key),
        added_nodes=sorted(map_b.nodes - map_a.nodes),
        removed_nodes=sorted(map_a.nodes - map_b.nodes),
        same_name_groups_a=map_a.namesake_groups(),
        same_name_groups_b=map_b.namesake_groups(),
    )
    # 引用出处：在 B 中生效、能解释 removed_edges 的闭路记录。
    for ref in map_b.closures:
        affected = [e.to_list() for e in delta.removed_edges if ref.matches(e)]
        if affected or ref not in map_a.closures:
            delta.closures_between.append({
                "citation": ref.citation,
                "closed_ref": [ref.u, ref.v] + ([ref.cls] if ref.cls else []),
                "affected_edges": affected,
            })
    for node_id in sorted(set(map_a.aliases) | set(map_b.aliases)):
        na, nb = map_a.aliases.get(node_id), map_b.aliases.get(node_id)
        if na != nb:
            delta.alias_changes.append({"node": node_id, "name_a": na, "name_b": nb})
    return delta


# ---------------------------------------------------------------------------
# 语句通行范围差异
# ---------------------------------------------------------------------------


@dataclass
class ScopeDelta:
    statement: str
    kind: str
    routes_added: list[Route] = field(default_factory=list)
    routes_removed: list[Route] = field(default_factory=list)
    edges_added: list[tuple[str, str, str]] = field(default_factory=list)
    edges_removed: list[tuple[str, str, str]] = field(default_factory=list)
    namesake_notes: list[str] = field(default_factory=list)
    identity_safe: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "statement": self.statement,
            "kind": self.kind,
            "routes_added": [{"nodes": r.nodes, "edges": [e.to_list() for e in r.edges]}
                             for r in self.routes_added],
            "routes_removed": [{"nodes": r.nodes, "edges": [e.to_list() for e in r.edges]}
                               for r in self.routes_removed],
            "edges_added": [list(k) for k in self.edges_added],
            "edges_removed": [list(k) for k in self.edges_removed],
            "namesake_notes": self.namesake_notes,
            "identity_safe": self.identity_safe,
        }


def _route_set(prog: CompiledProgram, name: str) -> dict[tuple[tuple[str, str, str], ...], Route]:
    cs = prog.statements.get(name)
    if cs is None:
        return {}
    return {r.key: r for r in cs.routes}


def namesake_notes_for(delta: MapDelta, scope: ScopeDelta, map_b: Map) -> list[str]:
    """为范围变化中触及的同名节点生成身份安全说明。"""
    notes: list[str] = []
    groups = map_b.namesake_groups()
    touched: set[str] = set()
    for r in scope.routes_added + scope.routes_removed:
        touched.update(r.nodes)
    for display, ids in groups.items():
        involved = [i for i in ids if i in touched]
        if involved:
            notes.append(
                f"显示名「{display}」对应多个真实节点身份：{ids}；"
                f"本次范围变化触及 {involved}。差异按节点 id 与边三元组计算，"
                f"不得把 {involved[0]} 的新连通性记到另一个同名路口 "
                f"{[i for i in ids if i not in involved] or ids} 上。"
            )
    # 新增/移除边本身若连接同名组节点，也提示一次。
    for edge in delta.added_edges + delta.removed_edges:
        for display, ids in groups.items():
            hits = [n for n in (edge.u, edge.v) if n in ids]
            if hits:
                note = (f"变更道路 {edge.describe()} 触及同名站点 {hits}（显示名「{display}」，"
                        f"同组真实身份 {ids}）；道路按精确三元组 {edge.key} 登记，"
                        f"不得按显示名把它归到组内其他节点。")
                if note not in notes:
                    notes.append(note)
    return notes


def diff_scope(prog_a: CompiledProgram, prog_b: CompiledProgram, statement: str,
               map_delta: MapDelta | None = None) -> ScopeDelta | None:
    if statement not in prog_a.statements and statement not in prog_b.statements:
        return None
    kind = (prog_b.statements.get(statement) or prog_a.statements[statement]).kind
    ra = _route_set(prog_a, statement)
    rb = _route_set(prog_b, statement)
    added_keys = [k for k in rb if k not in ra]
    removed_keys = [k for k in ra if k not in rb]
    scope = ScopeDelta(
        statement=statement, kind=kind,
        routes_added=[rb[k] for k in sorted(added_keys, key=lambda k: [str(x) for t in k for x in t])],
        routes_removed=[ra[k] for k in sorted(removed_keys, key=lambda k: [str(x) for t in k for x in t])],
        edges_added=sorted(prog_b.statements[statement].edge_keys - prog_a.statements.get(statement).edge_keys if statement in prog_a.statements else prog_b.statements[statement].edge_keys),
        edges_removed=sorted(prog_a.statements[statement].edge_keys - prog_b.statements[statement].edge_keys if statement in prog_b.statements else prog_a.statements[statement].edge_keys),
    )
    md = map_delta or diff_maps(prog_a.map, prog_b.map)
    scope.namesake_notes = namesake_notes_for(md, scope, prog_b.map)
    return scope


@dataclass
class DiffReport:
    title: str
    map_delta: MapDelta
    scope_deltas: list[ScopeDelta]
    statements_only_in_a: list[str] = field(default_factory=list)
    statements_only_in_b: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "map": self.map_delta.to_dict(),
            "scopes": [s.to_dict() for s in self.scope_deltas],
            "statements_only_in_a": self.statements_only_in_a,
            "statements_only_in_b": self.statements_only_in_b,
            "identity_policy": "所有身份键均为节点 id 与 (u,v,class) 精确边三元组；显示名仅用于展示与同名告警。",
        }


def diff_revisions(package: Package, rev_a: int, rev_b: int) -> DiffReport:
    from .compiler import compile_package

    prog_a = compile_package(package, rev=rev_a)
    prog_b = compile_package(package, rev=rev_b)
    md = diff_maps(prog_a.map, prog_b.map)
    names = sorted(set(prog_a.statements) | set(prog_b.statements))
    scopes: list[ScopeDelta] = []
    for name in names:
        sd = diff_scope(prog_a, prog_b, name, md)
        if sd is not None:
            scopes.append(sd)
    return DiffReport(
        title=f"{package.folder.name} 修订 rev{rev_a} -> rev{rev_b}",
        map_delta=md,
        scope_deltas=scopes,
        statements_only_in_a=sorted(set(prog_a.statements) - set(prog_b.statements)),
        statements_only_in_b=sorted(set(prog_b.statements) - set(prog_a.statements)),
    )


def diff_packages(folder_a: str | Package, folder_b: str | Package) -> DiffReport:
    from .compiler import compile_package

    pkg_a = folder_a if isinstance(folder_a, Package) else load_package(folder_a)
    pkg_b = folder_b if isinstance(folder_b, Package) else load_package(folder_b)
    prog_a = compile_package(pkg_a)
    prog_b = compile_package(pkg_b)
    md = diff_maps(prog_a.map, prog_b.map)
    names = sorted(set(prog_a.statements) | set(prog_b.statements))
    scopes = [sd for name in names if (sd := diff_scope(prog_a, prog_b, name, md)) is not None]
    return DiffReport(
        title=f"地图包 {pkg_a.folder} -> {pkg_b.folder}",
        map_delta=md,
        scope_deltas=scopes,
        statements_only_in_a=sorted(set(prog_a.statements) - set(prog_b.statements)),
        statements_only_in_b=sorted(set(prog_b.statements) - set(prog_a.statements)),
    )


# ---------------------------------------------------------------------------
# 朴素（错误）对照：按显示名做差异，用于测试证明同名陷阱
# ---------------------------------------------------------------------------


def naive_display_reachable(prog: CompiledProgram, statement: str) -> dict[str, set[str]]:
    """朴素实现：把每条路线的节点替换为 aliases 显示名，返回 显示名->路线键。

    仅用于测试/演示，证明按显示名归并会丢失真实身份差异。
    """

    cs = prog.statements.get(statement)
    result: dict[str, set[tuple[str, ...]]] = {}
    if cs is None:
        return {}
    for route in cs.routes:
        display_seq = tuple(prog.map.display(n) for n in route.nodes)
        for name in set(display_seq):
            result.setdefault(name, set()).add(display_seq)
    return result

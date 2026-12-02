"""把源码语句针对特定地图修订编译为可核对的产物。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .engine import (
    BlockedEvent,
    Config,
    ExclusionPolicy,
    NameResolver,
    NFABuilder,
    Route,
    CompileError,
    ExcludeRule,
    Simulation,
    find_trace,
    initial_configs,
    resolve_node_route,
    simulate_route,
    step_configs,
)
from .language import Document, OnceStmt, parse_document
from .model import Edge, Map, Package, load_package


COMPILER_VERSION = "pathlang-compiler/1"
MAX_ENUM_LEN = 18
MAX_ENUM_ROUTES = 1000


@dataclass
class CheckOutcome:
    allowed: bool
    statement: str
    route: Route
    trace: list[Any] = field(default_factory=list)
    blocked: list[BlockedEvent] = field(default_factory=list)
    reason: str = ""
    explanation: str = ""
    check_used: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "statement": self.statement,
            "route_nodes": self.route.nodes,
            "route_edges": [e.to_list() for e in self.route.edges],
            "trace": [
                {"kind": t.kind, "atom": t.atom, "description": t.description,
                 "edge": t.edge.to_list() if t.edge else None, "effect": t.effect}
                for t in self.trace
            ],
            "reason": self.reason,
            "explanation": self.explanation,
            "check_used": self.check_used,
        }


@dataclass
class CompiledStatement:
    name: str
    kind: str                      # "path" | "zone"
    line: int
    raw: str
    nfa: Any
    routes: list[Route]
    truncated: bool
    edge_keys: set[tuple[str, str, str]]
    node_ids: set[str]

    def route_dicts(self) -> list[dict[str, Any]]:
        return [
            {"nodes": r.nodes, "edges": [e.to_list() for e in r.edges]}
            for r in self.routes
        ]


class CompiledProgram:
    def __init__(self, package: Package | None, map_: Map, document: Document,
                 names: dict[str, Any]):
        self.package = package
        self.map = map_
        self.document = document
        self.names = names
        self.resolver = NameResolver(document, map_, names)
        self.exclude_rules: list[ExcludeRule] = self.resolver.build_exclude_rules()
        self.policy = ExclusionPolicy(self.exclude_rules)
        self.effects: dict[str, str] = {}
        for stmt in document.statements:
            if isinstance(stmt, OnceStmt):
                self.effects[stmt.target] = stmt.qualification
        # 当前修订下已闭路的精确边 -> 出处。核对路线时这些边一律不可通行，
        # 即使调用方给出了包含它们的具体边序列。
        active_keys = map_.edge_keys()
        self.closed_edge_citations: dict[tuple[str, str, str], str] = {}
        for ref in map_.closures:
            for edge in map_.history_edges:
                if ref.matches(edge) and edge.key not in active_keys:
                    self.closed_edge_citations[edge.key] = (
                        f"{ref.citation} 闭路引用 [{ref.u}, {ref.v}"
                        f"{', ' + ref.cls if ref.cls else ''}]"
                    )
        self.statements: dict[str, CompiledStatement] = {}
        self.realized: dict[str, set[tuple[str, str, str]]] = {}
        self._compile_all()
        self._realize_scopes()

    # -- 编译 ---------------------------------------------------------------

    def _compile_all(self) -> None:
        for stmt in self.document.statements:
            kind = type(stmt).__name__
            if kind not in ("PathDef", "ZoneDef"):
                continue
            builder = NFABuilder(self.resolver, self.effects)
            frag = builder.build_root(stmt.expr)
            nfa = builder.nfa
            nfa.start_state = frag.start
            nfa.accept_state = frag.end
            # 作用域实现用空排除策略：zone 描述的是命名区域本身的连通，
            # 不应被全局排除策略反过来改写。
            routes, truncated = enumerate_routes(nfa, self.map, ExclusionPolicy([]))
            edge_keys: set[tuple[str, str, str]] = set()
            node_ids: set[str] = set()
            for r in routes:
                edge_keys.update(r.key)
                node_ids.update(r.nodes)
            self.statements[stmt.name] = CompiledStatement(
                name=stmt.name, kind="path" if kind == "PathDef" else "zone",
                line=stmt.line, raw=stmt.raw, nfa=nfa, routes=routes,
                truncated=truncated, edge_keys=edge_keys, node_ids=node_ids,
            )

    def _realize_scopes(self) -> None:
        for rule in self.exclude_rules:
            if rule.scope.kind == "def" and rule.scope.ref:
                stmt = self.statements.get(rule.scope.ref)
                self.realized[rule.scope.ref] = set(stmt.edge_keys) if stmt else set()

    # -- 核对 ---------------------------------------------------------------

    def statement_names(self) -> list[str]:
        return list(self.statements)

    def check(self, route: Route, statement: str = "pass") -> CheckOutcome:
        if statement not in self.statements:
            raise CompileError(
                f"语句 {statement!r} 不存在；已编译：{self.statement_names()}"
            )
        cs = self.statements[statement]
        # 版本闭路优先：路线若使用当前修订已关闭的精确边，直接否决并给出出处。
        for idx, edge in enumerate(route.edges):
            cite = self.closed_edge_citations.get(edge.key)
            if cite:
                explanation = (
                    f"路线第 {idx + 1} 段使用了当前 rev{self.map.rev} 已闭路的精确有向边：\n"
                    f"  道路：{edge.describe()}\n"
                    f"  出处：{cite}\n"
                    f"该边不属于本修订的通行地图，任何路径语句都不能据此判定路线允许；"
                    f"请在当前地图上寻找余段或走现场交接。"
                )
                blocked = [BlockedEvent(
                    position=idx, edge=edge, reason="closed_edge", detail=explanation,
                    rule_declaration=cite)]
                return CheckOutcome(False, statement, route, [], blocked,
                                    "closed_edge", explanation, [])
        sim = simulate_route(cs.nfa, route, self.policy, realized=self.realized)
        accepted = any(cfg_state == cs.nfa.accept_state for cfg_state, _ in sim.final_configs)
        if accepted:
            trace = find_trace(cs.nfa, route, self.policy, realized=self.realized,
                               accept_state=cs.nfa.accept_state)
            used = sorted({q for _, used_set in sim.final_configs for q in used_set})
            expl = self._accept_explanation(statement, route, trace.steps, used)
            return CheckOutcome(True, statement, route, trace.steps, sim.blocked,
                                "", expl, used)
        # 策略级排除优先解释：即使模式原子本身不匹配被排除道路，也要明确引用
        # 是哪条 exclude 声明、哪条精确道路否决了该路线。
        for edge in route.edges:
            rules = self.policy.forbidden(edge, self.realized)
            if rules:
                rule = rules[0]
                reason = "excluded"
                explanation = (
                    f"路线被排除声明否决：\n"
                    f"  声明（第 {rule.line} 行）：{rule.declaration}\n"
                    f"  命中范围：{rule.scope.name}（{rule.scope.kind}）\n"
                    f"  精确道路：{edge.describe()}（道路类 {edge.cls}）\n"
                    f"  目标道路类：{sorted(rule.target_classes)}"
                )
                blocked = list(sim.blocked) + [
                    BlockedEvent(position=route.edges.index(edge), edge=edge,
                                 reason="excluded", detail=explanation,
                                 rule_declaration=rule.declaration)
                ]
                return CheckOutcome(False, statement, route, [], blocked, reason, explanation, [])
        reason, explanation = self._reject_explanation(cs, route, sim)
        return CheckOutcome(False, statement, route, [], sim.blocked, reason, explanation, [])

    def check_nodes(self, nodes: list[str], statement: str = "pass",
                    classes: list[str] | None = None) -> list[CheckOutcome]:
        routes = resolve_node_route(nodes, self.map, classes)
        return [self.check(r, statement) for r in routes]

    def _accept_explanation(self, statement, route, steps, used) -> str:
        parts = [f"路线被语句 {statement!r} 接受："]
        for st in steps:
            parts.append("  · " + st.description)
        if used:
            parts.append(f"验票资格状态：{', '.join(sorted(used))} 已使用（once，仅一次）")
        if self.policy.rules:
            hit = [r for e in route.edges for r in self.policy.forbidden(e, self.realized)]
            if not hit:
                parts.append("排除规则未命中本路线。")
        return "\n".join(parts)

    def _reject_explanation(self, cs: CompiledStatement, route: Route, sim: Simulation) -> tuple[str, str]:
        if sim.last_blocked is not None:
            b = sim.last_blocked
            if b.reason == "excluded":
                return "excluded", (
                    f"路线在第 {b.position + 1} 段 {b.edge.describe()} 被排除声明拒绝：\n"
                    f"  声明：{b.rule_declaration}\n"
                    f"  精确道路：{b.edge.describe()}（道路类 {b.edge.cls}）\n"
                    f"  {b.detail}"
                )
            if b.reason == "once":
                return "once_violation", (
                    f"路线在第 {b.position + 1} 段 {b.edge.describe()} 重复使用单次资格：\n  {b.detail}"
                )
            return "pattern_mismatch", (
                f"路线在第 {b.position + 1} 段 {b.edge.describe()} 偏离语句 {cs.name!r}：\n  {b.detail}\n"
                f"  语句原文：{cs.raw}"
            )
        # 没有明确阻断事件：可能在路线末端仍未到达接受状态（少走/多走）。
        expected = self._expected_atoms(cs, sim.final_configs)
        return "incomplete", (
            f"路线走完后未到达语句 {cs.name!r} 的接受位置。\n"
            f"  语句原文：{cs.raw}\n"
            f"  路线：{route.describe()}\n"
            f"  末端仍可继续的区段名：{expected or '（无；模式已结束或配置不可达）'}"
        )

    def _expected_atoms(self, cs: CompiledStatement, configs: set[Config]) -> list[str]:
        names: list[str] = []
        for state, _ in configs:
            for tr in cs.nfa.out[state]:
                if tr.kind == "edge" and tr.atom and tr.atom not in names:
                    names.append(tr.atom)
                elif tr.kind == "guard" and tr.atom and tr.atom not in names:
                    names.append(f"站点:{tr.atom}")
        return names

    # -- 产物序列化 ---------------------------------------------------------

    def artifact(self) -> dict[str, Any]:
        return {
            "compiler": COMPILER_VERSION,
            "map_rev": self.map.rev,
            "map_fingerprint": self.map.fingerprint(),
            "source_sha256": self.package.source_sha256 if self.package else None,
            "manifest_verified": self.package.manifest_verified if self.package else False,
            "names_registry": self.names,
            "road_classes": self.resolver.road_classes,
            "labels_absent_in_this_revision": self.resolver.unmapped_labels,
            "node_identities": sorted(self.map.nodes),
            "display_names": self.map.aliases,
            "exclude_rules": [
                {
                    "declaration": r.declaration,
                    "line": r.line,
                    "target": r.target,
                    "target_classes": sorted(r.target_classes),
                    "scope": {"name": r.scope.name, "kind": r.scope.kind,
                              "classes": sorted(r.scope.classes),
                              "nodes": sorted(r.scope.nodes),
                              "ref": r.scope.ref},
                    "concrete_excluded_edges": [
                        e.to_list() for e in self.map.history_edges
                        if r.hits(e, self.realized)
                    ],
                }
                for r in self.exclude_rules
            ],
            "once_effects": [
                {"qualification": q, "at": target} for target, q in self.effects.items()
            ],
            "statements": [
                {
                    "name": cs.name,
                    "kind": cs.kind,
                    "line": cs.line,
                    "raw": cs.raw,
                    "realized_route_count": len(cs.routes),
                    "enumeration_truncated": cs.truncated,
                    "realized_nodes": sorted(cs.node_ids),
                    "realized_edges": sorted(sorted(k) for k in cs.edge_keys),
                    "routes": cs.route_dicts()[:MAX_ENUM_ROUTES],
                }
                for cs in self.statements.values()
            ],
            "same_name_groups": self.map.namesake_groups(),
            "closed_edges": [
                {"edge": list(key), "citation": cite}
                for key, cite in sorted(self.closed_edge_citations.items())
            ],
        }


def compile_document(document: Document, map_: Map, names: dict[str, Any] | None = None,
                     package: Package | None = None) -> CompiledProgram:
    return CompiledProgram(package=package, map_=map_, document=document, names=names or {})


def compile_package(package: Package, rev: int | None = None,
                    source_text: str | None = None) -> CompiledProgram:
    text = source_text if source_text is not None else package.source_text
    document = parse_document(text)
    map_ = package.map_at(rev)
    return compile_document(document, map_, package.names, package)


# ---------------------------------------------------------------------------
# 作用域路线枚举（产品搜索的基础原语）
# ---------------------------------------------------------------------------


def enumerate_routes(nfa: Any, map_: Map, policy: ExclusionPolicy,
                     max_len: int = MAX_ENUM_LEN,
                     max_routes: int = MAX_ENUM_ROUTES,
                     realized: dict[str, set[tuple[str, str, str]]] | None = None
                     ) -> tuple[list[Route], bool]:
    """在地图上枚举该 NFA 可接受的简单路线（按节点不重复剪枝）。

    合成地图规模很小；带环的重复模式在真实导览中只需简单路线即可到达终点，
    长度与条数上限会显式标记 ``truncated``，绝不静默截断。
    """

    routes: list[Route] = []
    truncated = False
    for start_node in sorted(map_.nodes):
        init = initial_configs(nfa, start_node)
        if not init:
            continue
        if nfa.accept_state is not None and any(st == nfa.accept_state for st, _ in init):
            routes.append(Route(nodes=[start_node], edges=[]))
        stack: list[tuple[str, list[str], list[Edge], set[Config]]] = [
            (start_node, [start_node], [], init)
        ]
        while stack:
            if len(routes) >= max_routes:
                return routes, True
            node, path_nodes, path_edges, configs = stack.pop()
            if nfa.accept_state is not None and any(st == nfa.accept_state for st, _ in configs):
                routes.append(Route(nodes=list(path_nodes), edges=list(path_edges)))
            if len(path_edges) >= max_len:
                continue
            for edge in map_.outgoing(node):
                if edge.v in path_nodes:
                    continue
                result = step_configs(nfa, configs, edge, len(path_edges), policy, realized)
                if result.configs:
                    stack.append((
                        edge.v,
                        path_nodes + [edge.v],
                        path_edges + [edge],
                        result.configs,
                    ))
    # 去重（同一关键路线可能从不同配置路径重复到达）
    seen: set[tuple[tuple[str, str, str], ...]] = set()
    unique: list[Route] = []
    for r in routes:
        if r.key in seen:
            continue
        seen.add(r.key)
        unique.append(r)
    return unique, len(unique) >= max_routes


def load_and_compile(folder: str | Path, rev: int | None = None) -> CompiledProgram:
    package = load_package(folder)
    return compile_package(package, rev=rev)

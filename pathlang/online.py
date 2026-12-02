"""在途行程的在线续接核对与现场交接分级。

核心原则（对应任务约束）：

1. 续接只从该行程**实际走过的节点与边**回放得到的模式配置出发，在当前
   修订地图上向前搜索余段；旧导览里未走的部分不参与可达性证明。
2. 验票资格状态来自实际边回放与设备回执（``check_spent``）。同一票重新
   获取导览只是重新编译地图与语句，不会重置 ``once`` 资格，也不会因新路
   绕过 Check 而“获得”新的验票资格。
3. 已在另一条仍可行分支上的游客给出可续余段；走不通的行程给出精确的
   阻断声明与道路（闭路变更、exclude 声明、单行/禁折返登记、模式缺口）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .compiler import CompiledProgram, compile_package
from .engine import (
    BlockedEvent,
    Route,
    TraceStep,
    find_trace,
    resolve_node_route,
    simulate_route,
    step_configs,
)
from .model import Package, Visit, package_with_overlay


MAX_SUFFIX_LEN = 24
MAX_SUFFIX_CANDIDATES = 30


# ---------------------------------------------------------------------------
# 结果结构
# ---------------------------------------------------------------------------


@dataclass
class SuffixCandidate:
    nodes: list[str]
    edges: list[list[str]]
    matched_statement: str
    trace: list[dict[str, Any]]
    check_used: list[str]
    prefix_edges: list[list[str]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": self.nodes,
            "edges": self.edges,
            "matched_statement": self.matched_statement,
            "trace": self.trace,
            "check_used": self.check_used,
            "prefix_edges": self.prefix_edges,
        }


@dataclass
class Blocker:
    kind: str
    message: str
    citation: str = ""
    edges: list[list[str]] = field(default_factory=list)
    node: str | None = None
    expected_atoms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "message": self.message,
            "citation": self.citation,
            "edges": self.edges,
            "node": self.node,
            "expected_atoms": self.expected_atoms,
        }


@dataclass
class OldPlanCheck:
    matched_route: dict[str, Any]
    remainder_edges: list[list[str]]
    remainder_open_now: bool
    closed_remainder_edges: list[list[str]]
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched_route": self.matched_route,
            "remainder_edges": self.remainder_edges,
            "remainder_open_now": self.remainder_open_now,
            "closed_remainder_edges": self.closed_remainder_edges,
            "note": self.note,
        }


@dataclass
class TripVerdict:
    visit_id: str
    status: str                         # continuable | needs_handover
    current_node: str
    mode: str | None
    receipt_check_spent: bool
    statement: str
    prefix_resolutions: list[dict[str, Any]]
    receipt_consistent: bool | None
    continuations: list[SuffixCandidate]
    blockers: list[Blocker]
    old_plan: list[OldPlanCheck]
    citations: list[str]
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "visit_id": self.visit_id,
            "status": self.status,
            "current_node": self.current_node,
            "mode": self.mode,
            "receipt_check_spent": self.receipt_check_spent,
            "statement": self.statement,
            "receipt_consistent_with_actual_edges": self.receipt_consistent,
            "prefix_resolutions": self.prefix_resolutions,
            "continuations": [c.to_dict() for c in self.continuations],
            "blockers": [b.to_dict() for b in self.blockers],
            "old_plan_recheck": [o.to_dict() for o in self.old_plan],
            "citations": self.citations,
            "summary": self.summary,
            "refetch_policy": "重新取导览只重新编译当前地图与语句；验票资格以实际走过的边和设备回执为准，不重置、不补发。",
        }


@dataclass
class TriageReport:
    package: str
    rev: int | None
    map_fingerprint: str
    source_sha256: str | None
    statement: str
    trips: list[TripVerdict]
    compiler_warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "map_rev": self.rev,
            "map_fingerprint": self.map_fingerprint,
            "source_sha256": self.source_sha256,
            "statement": self.statement,
            "compiler_warnings": self.compiler_warnings,
            "summary": {
                "continuable": [t.visit_id for t in self.trips if t.status == "continuable"],
                "needs_handover": [t.visit_id for t in self.trips if t.status == "needs_handover"],
            },
            "trips": [t.to_dict() for t in self.trips],
        }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _main_path_name(prog: CompiledProgram, requested: str | None) -> str:
    if requested and requested in prog.statements:
        return requested
    if "pass" in prog.statements:
        return "pass"
    paths = [name for name, cs in prog.statements.items() if cs.kind == "path"]
    if paths:
        return sorted(paths)[0]
    raise ValueError("源码中没有可用于行程核对的 path 语句")


def triage_program(prog: CompiledProgram, base_prog: CompiledProgram | None = None,
                   statement: str | None = None) -> TriageReport:
    name = _main_path_name(prog, statement)
    cs = prog.statements[name]
    package = prog.package
    trips: list[TripVerdict] = []
    for visit in (package.visits() if package else []):
        trips.append(_triage_one(visit, prog, cs, name, base_prog))
    return TriageReport(
        package=package.folder.name if package else "<in-memory>",
        rev=prog.map.rev,
        map_fingerprint=prog.map.fingerprint(),
        source_sha256=package.source_sha256 if package else None,
        statement=name,
        trips=trips,
        compiler_warnings=list(prog.resolver.unmapped_labels),
    )


def triage_package(package: Package, rev: int | None = None,
                   statement: str | None = None, include_base_plan: bool = True,
                   overlay: dict[str, Any] | None = None) -> TriageReport:
    if overlay:
        package = package_with_overlay(package, overlay)
    prog = compile_package(package, rev=rev)
    base_prog = compile_package(package, rev=1) if include_base_plan else None
    return triage_program(prog, base_prog, statement)


# ---------------------------------------------------------------------------
# 单个行程
# ---------------------------------------------------------------------------


def _triage_one(visit: Visit, prog: CompiledProgram, cs, stmt_name: str,
               base_prog: CompiledProgram | None) -> TripVerdict:
    cur = visit.walked[-1] if visit.walked else ""
    citations: list[str] = [cs.raw]
    for rule in prog.exclude_rules:
        citations.append(rule.declaration)
    for change in prog.map.changes:
        citations.append(
            f"changes[rev={change.get('rev')}] "
            f"closed={change.get('closed')!r} added={change.get('added')!r}"
        )
    for rec in visit.raw.get("_closures", []) or []:
        if str(rec.get("applies_to", "")) == visit.id:
            citations.append(f"scenario.closures 登记：{rec}")

    prefix_resolutions: list[dict[str, Any]] = []
    surviving: list[tuple[Route, set, list[str]]] = []  # (prefix route, final configs, used)
    prefix_error: str | None = None
    try:
        prefix_routes = resolve_node_route(visit.walked, prog.map)
    except Exception as exc:  # 节点序列在地图中无法解析
        prefix_routes = []
        prefix_error = str(exc)

    for pr in prefix_routes:
        sim = simulate_route(cs.nfa, pr, prog.policy, realized=prog.realized)
        used = sorted({q for _, used_set in sim.final_configs for q in used_set})
        ok = bool(sim.layers and all(layer for layer in sim.layers[1:])) and bool(sim.final_configs)
        resolution = {
            "edges": [e.to_list() for e in pr.edges],
            "edge_classes": pr.edge_classes(),
            "replay_survives": ok,
            "check_used_by_prefix": used,
            "blocked": [
                {"position": b.position, "edge": b.edge.to_list(), "reason": b.reason,
                 "detail": b.detail, "rule_declaration": b.rule_declaration}
                for b in sim.blocked
            ],
        }
        prefix_resolutions.append(resolution)
        if ok:
            surviving.append((pr, sim.final_configs, used))

    receipt_consistent: bool | None = None
    if surviving:
        used_union = {q for _, configs, _used_list in surviving
                      for _state, uset in configs for q in uset}
        effect_quals = set(prog.effects.values()) or {"RequireCheck"}
        actually_spent = bool(used_union & effect_quals)
        receipt_consistent = (bool(visit.check_spent) == actually_spent)
    elif prefix_error is not None:
        pass

    blockers: list[Blocker] = []
    continuations: list[SuffixCandidate] = []

    if prefix_error is not None:
        blockers.append(Blocker(
            kind="unresolved_prefix",
            message=f"已走节点序列无法在地图上解析为实际边：{prefix_error}",
            citation="visits.walked 与 edges 必须一致",
        ))

    if not surviving and prefix_error is None:
        # 前缀本身就无法在当前语句+策略下回放。
        for res in prefix_resolutions:
            for b in res["blocked"]:
                blockers.append(Blocker(
                    kind=b["reason"] if b["reason"] in ("excluded", "once") else "prefix_mismatch",
                    message=b["detail"], citation=b["rule_declaration"],
                    edges=[b["edge"]] if b["edge"] else []))
        if not blockers:
            blockers.append(Blocker(
                kind="prefix_mismatch",
                message="实际走过的前缀不能沿当前语句自动机继续（配置集为空）",
                citation=cs.raw))

    # 搜索余段：每个存活的前缀具体化分别搜索。
    seen_suffix_keys: set[tuple[tuple[str, str, str], ...]] = set()
    for prefix_route, init_configs, _used in surviving:
        candidates = _search_suffix(visit, prog, cs, init_configs)
        for cand in candidates:
            key = tuple(tuple(e) for e in cand.edges)
            if key in seen_suffix_keys:
                continue
            seen_suffix_keys.add(key)
            cand.prefix_edges = [e.to_list() for e in prefix_route.edges]
            continuations.append(cand)
            if len(continuations) >= MAX_SUFFIX_CANDIDATES:
                break

    old_plan = _recheck_old_plan(visit, base_prog, prog)

    # 没有可续余段 -> 精确阻断分析。
    if not continuations:
        blockers.extend(_analyze_blockers(visit, prog, cs, surviving))
        status = "needs_handover"
        summary = _handover_summary(visit, blockers, old_plan)
    else:
        status = "continuable"
        summary = (
            f"{visit.id} 已到达 {cur}（验票回执 check_spent={visit.check_spent}），"
            f"在当前 rev{prog.map.rev} 地图上找到 {len(continuations)} 条可续余段；"
            f"资格沿实际前缀携带，重新取导览不产生新验票资格。"
        )

    return TripVerdict(
        visit_id=visit.id, status=status, current_node=cur, mode=visit.mode,
        receipt_check_spent=visit.check_spent, statement=stmt_name,
        prefix_resolutions=prefix_resolutions,
        receipt_consistent=receipt_consistent,
        continuations=continuations, blockers=_dedupe_blockers(blockers),
        old_plan=old_plan, citations=_dedupe_str(citations), summary=summary,
    )


# ---------------------------------------------------------------------------
# 余段搜索（产品空间 DFS）
# ---------------------------------------------------------------------------


def _search_suffix(visit: Visit, prog: CompiledProgram, cs, init_configs: set) -> list[SuffixCandidate]:
    start_node = visit.walked[-1]
    earlier_nodes = set(visit.walked[:-1])
    results: list[SuffixCandidate] = []
    # 栈：(node, suffix_nodes, suffix_edges, configs)
    stack: list[tuple[str, list[str], list[Edge], set]] = [
        (start_node, [start_node], [], init_configs)
    ]
    while stack and len(results) < MAX_SUFFIX_CANDIDATES:
        node, path_nodes, path_edges, configs = stack.pop()
        if cs.nfa.accept_state is not None and any(st == cs.nfa.accept_state for st, _ in configs):
            suffix_route = Route(nodes=list(path_nodes), edges=list(path_edges))
            trace = find_trace(cs.nfa, suffix_route, prog.policy,
                               start_configs=init_configs, realized=prog.realized,
                               accept_state=cs.nfa.accept_state)
            used = sorted({q for _, uset in configs for q in uset})
            results.append(SuffixCandidate(
                nodes=list(path_nodes),
                edges=[e.to_list() for e in path_edges],
                matched_statement=cs.name,
                trace=[{"kind": t.kind, "atom": t.atom, "description": t.description,
                        "edge": t.edge.to_list() if t.edge else None, "effect": t.effect}
                       for t in trace.steps],
                check_used=used,
                prefix_edges=[],
            ))
        if len(path_edges) >= MAX_SUFFIX_LEN:
            continue
        reverse_target = path_nodes[-2] if len(path_nodes) >= 2 else (
            visit.walked[-2] if len(visit.walked) >= 2 else None)
        no_reverse_here = node in visit.no_reverse_nodes
        for edge in prog.map.outgoing(node):
            if edge.v in path_nodes:
                continue
            if edge.v in earlier_nodes:
                # 余段不重走已确认的历史节点。
                continue
            if no_reverse_here and reverse_target is not None and edge.v == reverse_target:
                # 该节点登记了禁止折返：跳过回头边（阻断分析会引用登记）。
                continue
            result = step_configs(cs.nfa, configs, edge, len(path_edges),
                                 prog.policy, prog.realized)
            if result.configs:
                stack.append((edge.v, path_nodes + [edge.v], path_edges + [edge],
                              result.configs))
    # 短路径优先，便于现场展示最直接的余段。
    results.sort(key=lambda c: (len(c.edges), c.nodes))
    return results


# ---------------------------------------------------------------------------
# 阻断分析
# ---------------------------------------------------------------------------


def _analyze_blockers(visit: Visit, prog: CompiledProgram, cs, surviving) -> list[Blocker]:
    blockers: list[Blocker] = []
    cur = visit.walked[-1] if visit.walked else ""
    configs_union: set = set()
    for _pr, cfg, _used in surviving:
        configs_union |= cfg

    history_out = prog.map.outgoing(cur, include_closed=True)
    active_keys = prog.map.edge_keys()
    if not history_out:
        blockers.append(Blocker(
            kind="dead_end",
            message=f"当前位置节点 {cur}（显示名 {prog.map.display(cur)}）在整张合成地图"
                    f"（含历史边）上没有任何出边，行程无法续接。",
            node=cur,
        ))

    for edge in history_out:
        if edge.key not in active_keys:
            ref = next((c for c in prog.map.closures if c.matches(edge)), None)
            cite = ref.citation if ref else "changes"
            blockers.append(Blocker(
                kind="closed_edge",
                message=f"前方道路 {edge.describe()} 在当前 rev{prog.map.rev} 已闭路，"
                        f"游客无法沿该边继续；这是精确有向边变更。",
                citation=cite,
                edges=[edge.to_list()],
                node=cur,
            ))
            continue
        # 活跃边：尝试从当前配置推进，给出模式/策略层面的原因。
        result = step_configs(cs.nfa, configs_union, edge, 0, prog.policy, prog.realized)
        for b in result.blocked:
            if b.reason == "excluded":
                blockers.append(Blocker(
                    kind="excluded", message=b.detail, citation=b.rule_declaration,
                    edges=[edge.to_list()], node=cur))
            elif b.reason == "once":
                blockers.append(Blocker(
                    kind="once", message=b.detail, citation="once RequireCheck at Check",
                    edges=[edge.to_list()], node=cur))
        if not result.configs and not result.blocked and configs_union:
            expected = prog._expected_atoms(cs, configs_union)
            blockers.append(Blocker(
                kind="pattern_gap",
                message=f"活跃道路 {edge.describe()} 不属于语句 {cs.name!r} 在当前行程位置"
                        f"允许的区段；模式等待的区段名为 {expected}。",
                citation=cs.raw, edges=[edge.to_list()], node=cur,
                expected_atoms=expected,
            ))

    for node in visit.no_reverse_nodes:
        blockers.append(Blocker(
            kind="no_reverse",
            message=f"行程 {visit.id} 在节点 {node}（显示名 {prog.map.display(node)}）"
                    f"被登记为不可折返（can_reverse=false）；即使存在回头路也不能用折返续接。",
            citation=f"scenario.closures: node={node}, can_reverse=false, applies_to={visit.id}",
            node=node,
        ))

    # 去重（同类同边）。
    return _dedupe_blockers(blockers)


def _recheck_old_plan(visit: Visit, base_prog: CompiledProgram | None,
                      current_prog: CompiledProgram) -> list[OldPlanCheck]:
    """用底图（rev=1）找出原导览中与已走前缀一致的路线，再用当前地图复检余段。

    旧计划未行部分**绝不**直接当作可达；这里只把它作为“原路线声称的余段”
    拿到当前版本上逐条验证。
    """

    if base_prog is None or "pass" not in base_prog.statements:
        return []
    base_cs = base_prog.statements["pass"]
    walked = visit.walked
    out: list[OldPlanCheck] = []
    for route in base_cs.routes:
        if len(route.nodes) < len(walked):
            continue
        if route.nodes[: len(walked)] != walked:
            continue
        remainder_edges = route.edges[len(walked) - 1 :]
        closed_now = [e.to_list() for e in remainder_edges if e.key not in current_prog.map.edge_keys()]
        open_now = [e.to_list() for e in remainder_edges if e.key in current_prog.map.edge_keys()]
        out.append(OldPlanCheck(
            matched_route={"nodes": route.nodes, "edges": [e.to_list() for e in route.edges]},
            remainder_edges=[e.to_list() for e in remainder_edges],
            remainder_open_now=not closed_now,
            closed_remainder_edges=closed_now,
            note=(
                f"旧导览路线与实际前缀 {walked} 一致；其未行余段在当前 rev{current_prog.map.rev} "
                f"{'仍全部通行' if not closed_now else f'有 {len(closed_now)} 条边已闭路'}。"
                f"续接结论以当前地图实际搜索为准，不沿用旧计划。"
            ),
        ))
    return out


def _handover_summary(visit: Visit, blockers: list[Blocker], old_plan: list[OldPlanCheck]) -> str:
    kinds = sorted({b.kind for b in blockers})
    roads = sorted({tuple(e) for b in blockers for e in b.edges})
    parts = [f"{visit.id} 在 {visit.walked[-1] if visit.walked else '?'} 无法自助续接，需现场交接。"]
    if kinds:
        parts.append("阻断类型：" + ", ".join(kinds))
    if roads:
        parts.append("确切道路：" + "；".join(f"{r[0]}->{r[1]}[{r[2]}]" for r in roads))
    closed_old = [e for o in old_plan for e in o.closed_remainder_edges]
    if closed_old:
        parts.append("旧路线未行余段中已闭路：" + "；".join(f"{e[0]}->{e[1]}[{e[2]}]" for e in closed_old) + "（不能据旧导览证明可达）")
    parts.append("交接时请向游客出示上述声明出处与精确边，并由现场决定改线/ escort/退票。")
    return " ".join(parts)


def _dedupe_blockers(blockers: list[Blocker]) -> list[Blocker]:
    seen: set[tuple[str, str, str]] = set()
    out: list[Blocker] = []
    for b in blockers:
        key = (b.kind, b.citation, json_safe_edges(b.edges))
        if key in seen:
            continue
        seen.add(key)
        out.append(b)
    return out


def json_safe_edges(edges: list[list[str]]) -> str:
    return repr(sorted(tuple(e) for e in edges))


def _dedupe_str(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out

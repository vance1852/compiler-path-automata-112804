"""把路径表达式编译为有限自动机并在真实路线上核对。

语义要点
--------

* 标识符按优先级解析为：已定义的 path/zone 名字（宏引用，可前向/相互引用）
  -> names.json 登记的站点绑定（节点锚点或道路类）-> 地图道路类 -> 节点 id。
* 表达式经 Thompson 构造为 NFA：道路类原子消耗一条真实有向边；节点站点原子
  是零消耗守卫（在当前节点上求值）；``*``/``+``/``?``/``{n,m}`` 给出重复语义，
  其中 ``*`` 与 ``?`` 允许空段。
* 名字引用编译为共享的命名子自动机片段，引用点用 ε 进入/返回；因此相互引用、
  递归环都对应一个有限 NFA，ε 闭包按状态不动点终止。
* ``once Q at Name`` 给名为 Name 的边原子附加单次资格效果：同一趟行程中该效果
  只能生效一次；在线续接时携带已用状态，重新取导览不会重置它。
* ``exclude`` 规则作为硬过滤器作用于所有边转移，并保留逐条命中的规则出处。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Any, Callable

from .language import (
    Alt,
    Atom,
    Concat,
    Document,
    Expr,
    Repeat,
)
from .model import Edge, Map


# ---------------------------------------------------------------------------
# 名字解析
# ---------------------------------------------------------------------------


class CompileError(ValueError):
    """编译期无法给出确定语义的问题。"""


@dataclass(frozen=True)
class ResolvedAtom:
    name: str
    kind: str                      # "ref" | "edge_class" | "node_site" | "edge_site"
    ref: str | None = None
    classes: frozenset[str] = frozenset()
    nodes: frozenset[str] = frozenset()

    def edge_matches(self, edge: Edge) -> bool:
        return self.kind in ("edge_class", "edge_site") and edge.cls in self.classes

    def node_matches(self, node_id: str) -> bool:
        return self.kind == "node_site" and node_id in self.nodes


@dataclass
class ScopePredicate:
    name: str
    kind: str                      # all | classes | nodes | edges | def
    classes: frozenset[str] = frozenset()
    nodes: frozenset[str] = frozenset()
    edges: frozenset[tuple[str, str, str]] = frozenset()
    ref: str | None = None

    def matches_edge(self, edge: Edge, realized: dict[str, set[tuple[str, str, str]]] | None = None) -> bool:
        if self.kind == "all":
            return True
        if self.kind == "classes":
            return edge.cls in self.classes
        if self.kind == "nodes":
            return edge.u in self.nodes or edge.v in self.nodes
        if self.kind == "edges":
            return edge.key in self.edges
        if self.kind == "def":
            return edge.key in (realized or {}).get(self.ref or "", set())
        return False


@dataclass
class ExcludeRule:
    target: str
    target_classes: frozenset[str]
    scope: ScopePredicate
    declaration: str
    line: int

    def hits(self, edge: Edge, realized=None) -> bool:
        return edge.cls in self.target_classes and self.scope.matches_edge(edge, realized)


class NameResolver:
    def __init__(self, document: Document, map_: Map, names: dict[str, Any] | None = None,
                 strict_labels: bool = False):
        self.document = document
        self.map = map_
        self.names = names or {}
        self.strict_labels = strict_labels
        self.site_bindings: dict[str, dict[str, Any]] = self.names.get("sites", {}) or {}
        self.scope_bindings: dict[str, dict[str, Any]] = self.names.get("scopes", {}) or {}
        self.road_classes = sorted({e.cls for e in map_.history_edges})
        self.node_ids = sorted(map_.nodes)
        # 源码里出现、但当前地图修订中还没有任何边使用的道路类标签
        # （典型：新版本才添的 Ferry）。编译仍成立——它在本地图上匹配 0 条边。
        self.unmapped_labels: list[str] = []

    def resolve_atom(self, name: str) -> ResolvedAtom:
        named = self.document.named()
        if name in named:
            return ResolvedAtom(name=name, kind="ref", ref=name)
        if name in self.site_bindings:
            binding = self.site_bindings[name] or {}
            if "node" in binding or "nodes" in binding:
                nodes = binding.get("nodes") or [binding["node"]]
                unknown = [n for n in nodes if n not in self.map.nodes]
                if unknown:
                    raise CompileError(
                        f"names.json 站点 {name!r} 绑定了地图中不存在的节点 {unknown}；"
                        f"真实节点身份为 {self.node_ids}"
                    )
                return ResolvedAtom(name=name, kind="node_site", nodes=frozenset(nodes))
            classes = binding.get("classes") or ([binding["edge_class"]] if binding.get("edge_class") else [])
            if classes:
                return ResolvedAtom(name=name, kind="edge_site", classes=frozenset(classes))
            raise CompileError(f"names.json 站点 {name!r} 缺少 node/nodes 或 edge_class/classes 绑定")
        if name in self.map.nodes:
            # 允许直接用真实节点 id 作零消耗锚点。
            return ResolvedAtom(name=name, kind="node_site", nodes=frozenset({name}))
        # 其余标识符一律视为道路类标签（开放词表）：地图中暂无该类边时，
        # 该原子在本修订上匹配空集；新路引入后自动变为可满足。
        if name not in self.road_classes and name not in self.unmapped_labels:
            self.unmapped_labels.append(name)
            if self.strict_labels:
                raise CompileError(
                    f"源码名字 {name!r} 不是地图道路类 {self.road_classes}、节点 id "
                    f"{self.node_ids}、已定义区段或 names.json 站点；strict_labels 下拒绝编译。"
                    + (f" 可能想写：{self._suggest(name)}" if self._suggest(name) else "")
                )
        return ResolvedAtom(name=name, kind="edge_class", classes=frozenset({name}))

    def resolve_scope(self, name: str | None) -> ScopePredicate:
        if name is None or name in ("all", "*", "every", "global"):
            return ScopePredicate(name=name or "all", kind="all")
        if name in self.scope_bindings:
            spec = self.scope_bindings[name] or {}
            kind = spec.get("kind", "all")
            if kind == "all":
                return ScopePredicate(name=name, kind="all")
            if kind == "classes":
                return ScopePredicate(name=name, kind="classes",
                                     classes=frozenset(spec.get("classes", [])))
            if kind == "nodes":
                return ScopePredicate(name=name, kind="nodes",
                                      nodes=frozenset(spec.get("nodes", [])))
            if kind == "edges":
                keys = {tuple(e) for e in spec.get("edges", [])}
                return ScopePredicate(name=name, kind="edges", edges=frozenset(keys))
            raise CompileError(f"names.json 作用域 {name!r} 的 kind={kind!r} 不受支持")
        if name in self.document.named():
            return ScopePredicate(name=name, kind="def", ref=name)
        available = list(self.scope_bindings) + list(self.document.named()) + ["all"]
        raise CompileError(
            f"exclude 的范围 {name!r} 未登记：可用作用域/区段为 {available}；"
            f"或在 names.json 的 scopes 中显式登记。"
        )

    def build_exclude_rules(self) -> list[ExcludeRule]:
        rules: list[ExcludeRule] = []
        for stmt in self.document.statements:
            if type(stmt).__name__ != "ExcludeStmt":
                continue
            target = self.resolve_atom(stmt.target)
            if target.kind == "ref":
                # 排除目标引用一个命名区段：取该名字表达式中出现的全部道路类。
                classes = self._classes_in_def(target.ref)
            elif target.kind in ("edge_class", "edge_site"):
                classes = set(target.classes)
            else:
                raise CompileError(
                    f"第 {stmt.line} 行 exclude {stmt.target} 的目标是节点站点，"
                    f"排除只能针对道路（道路类或道路区段）。"
                )
            scope = self.resolve_scope(stmt.scope)
            rules.append(ExcludeRule(
                target=stmt.target,
                target_classes=frozenset(classes),
                scope=scope,
                declaration=stmt.raw,
                line=stmt.line,
            ))
        return rules

    def _classes_in_def(self, name: str, seen: set[str] | None = None) -> set[str]:
        seen = seen or set()
        if name in seen:
            return set()
        seen.add(name)
        defs = self.document.named()
        if name not in defs:
            return set()
        found: set[str] = set()

        def walk(e: Expr) -> None:
            if isinstance(e, Atom):
                resolved = self.resolve_atom(e.name)
                if resolved.kind == "ref":
                    found.update(self._classes_in_def(resolved.ref, seen))
                else:
                    found.update(resolved.classes)
            elif isinstance(e, Concat):
                for p in e.parts:
                    walk(p)
            elif isinstance(e, Alt):
                for b in e.branches:
                    walk(b)
            elif isinstance(e, Repeat):
                walk(e.inner)

        walk(defs[name].expr)
        return found

    def _suggest(self, name: str) -> list[str]:
        candidates = self.road_classes + self.node_ids + list(self.site_bindings) + list(self.document.named())
        scored = sorted(candidates, key=lambda c: (_levenshtein(name.lower(), c.lower()), c))
        return [c for c, d in ((c, _levenshtein(name.lower(), c.lower())) for c in scored) if d <= 2][:4]


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        new = [i]
        for j, cb in enumerate(b, 1):
            new.append(min(new[-1] + 1, row[j] + 1, row[j - 1] + (ca != cb)))
        row = new
    return row[-1]


class ExclusionPolicy:
    def __init__(self, rules: list[ExcludeRule]):
        self.rules = rules

    def forbidden(self, edge: Edge, realized=None) -> list[ExcludeRule]:
        return [r for r in self.rules if r.hits(edge, realized)]

    def is_forbidden(self, edge: Edge, realized=None) -> bool:
        return any(r.hits(edge, realized) for r in self.rules)


# ---------------------------------------------------------------------------
# 路线
# ---------------------------------------------------------------------------


@dataclass
class Route:
    nodes: list[str]
    edges: list[Edge] = field(default_factory=list)
    note: str = ""

    def __post_init__(self) -> None:
        if self.edges and len(self.edges) != len(self.nodes) - 1:
            raise ValueError(
                f"路线节点数 {len(self.nodes)} 与边数 {len(self.edges)} 不匹配"
            )
        for i, e in enumerate(self.edges):
            if e.u != self.nodes[i] or e.v != self.nodes[i + 1]:
                raise ValueError(
                    f"第 {i + 1} 条边 {e.describe()} 与节点序列 "
                    f"{self.nodes[i]}->{self.nodes[i + 1]} 不一致"
                )

    @property
    def key(self) -> tuple[tuple[str, str, str], ...]:
        return tuple(e.key for e in self.edges)

    def edge_classes(self) -> list[str]:
        return [e.cls for e in self.edges]

    def describe(self) -> str:
        seq = [self.nodes[0]]
        for e in self.edges:
            seq.append(f"--{e.cls}-->")
            seq.append(e.v)
        return " ".join(seq)


def resolve_node_route(nodes: list[str], map_: Map, classes: list[str] | None = None) -> list[Route]:
    """把有序节点序列解析为一条或多条具体边序列。

    平行边（同端点、不同道路类）会产生多个候选；若调用方给了 ``classes``，
    则按每段的道路类精确选择。
    """

    if len(nodes) < 2:
        return [Route(nodes=list(nodes), edges=[])]
    if classes is not None and len(classes) != len(nodes) - 1:
        raise CompileError("道路类数量必须与节点间隔数一致")
    gaps: list[list[Edge]] = []
    for i in range(len(nodes) - 1):
        u, v = nodes[i], nodes[i + 1]
        candidates = map_.edges_between(u, v, include_closed=True)
        if classes is not None:
            wanted = classes[i]
            picked = [e for e in candidates if e.cls == wanted]
            if not picked:
                available = sorted({e.cls for e in candidates})
                raise CompileError(
                    f"路线第 {i + 1} 段 {u}->{v} 没有道路类 {wanted!r}；"
                    f"该端点对的实际道路类为 {available or '无（边可能已闭路）'}"
                )
            gaps.append(picked)
        else:
            if not candidates:
                raise CompileError(
                    f"节点序列在第 {i + 1} 段 {u}->{v} 之间没有任何有向边"
                    f"（地图节点：{sorted(map_.nodes)}）"
                )
            gaps.append(candidates)
    routes: list[Route] = []
    for combo in product(*gaps):
        routes.append(Route(nodes=list(nodes), edges=list(combo)))
    return routes


# ---------------------------------------------------------------------------
# NFA
# ---------------------------------------------------------------------------


@dataclass
class Trans:
    kind: str                          # eps | guard | edge
    to: int
    atom: str = ""
    classes: frozenset[str] = frozenset()
    nodes: frozenset[str] = frozenset()
    effect: str | None = None
    line: int = 0

    def matches_edge(self, edge: Edge) -> bool:
        return self.kind == "edge" and edge.cls in self.classes

    def matches_node(self, node_id: str) -> bool:
        return self.kind == "guard" and node_id in self.nodes


class NFA:
    def __init__(self) -> None:
        self.out: list[list[Trans]] = []
        self.start_state: int | None = None
        self.accept_state: int | None = None

    def state(self) -> int:
        self.out.append([])
        return len(self.out) - 1

    def add(self, src: int, trans: Trans) -> None:
        self.out[src].append(trans)


@dataclass
class Fragment:
    start: int
    end: int


class NFABuilder:
    """Thompson 构造；命名定义共享子自动机片段，引用点独立 ε 接线。"""

    def __init__(self, resolver: NameResolver, effects: dict[str, str]):
        self.resolver = resolver
        self.effects = effects
        self.nfa = NFA()
        self.bank: dict[str, Fragment] = {}

    def new_state(self) -> int:
        return self.nfa.state()

    def eps(self, src: int, dst: int) -> None:
        self.nfa.add(src, Trans(kind="eps", to=dst))

    def build_root(self, expr: Expr) -> Fragment:
        return self.build(expr)

    def def_fragment(self, name: str) -> Fragment:
        """取得（必要时先构造）某个命名定义的共享片段。"""
        if name in self.bank:
            return self.bank[name]
        defs = self.resolver.document.named()
        if name not in defs:
            raise CompileError(f"引用了未定义的名字 {name!r}")
        dstart = self.new_state()
        dend = self.new_state()
        self.bank[name] = Fragment(dstart, dend)  # 先登记以支持递归引用
        body = self.build(defs[name].expr)
        self.eps(dstart, body.start)
        self.eps(body.end, dend)
        return self.bank[name]

    def ref_site(self, name: str) -> Fragment:
        """一个引用点：独立入口/出口，ε 进入共享定义片段，结束后回到本点接续。"""
        target = self.def_fragment(name)
        entry = self.new_state()
        exit_ = self.new_state()
        self.eps(entry, target.start)
        self.eps(target.end, exit_)
        return Fragment(entry, exit_)

    def build(self, expr: Expr) -> Fragment:
        if isinstance(expr, Atom):
            return self.build_atom(expr)
        if isinstance(expr, Concat):
            frag = self.build(expr.parts[0])
            for part in expr.parts[1:]:
                nxt = self.build(part)
                self.eps(frag.end, nxt.start)
                frag = Fragment(frag.start, nxt.end)
            return frag
        if isinstance(expr, Alt):
            split = self.new_state()
            join = self.new_state()
            for branch in expr.branches:
                bf = self.build(branch)
                self.eps(split, bf.start)
                self.eps(bf.end, join)
            return Fragment(split, join)
        if isinstance(expr, Repeat):
            return self.build_repeat(expr)
        raise CompileError(f"不支持的表达式节点 {type(expr).__name__}")

    def build_atom(self, atom: Atom) -> Fragment:
        resolved = self.resolver.resolve_atom(atom.name)
        line = atom.pos.line if atom.pos else 0
        if resolved.kind == "ref":
            return self.ref_site(resolved.ref or atom.name)
        s = self.new_state()
        e = self.new_state()
        if resolved.kind == "node_site":
            self.nfa.add(s, Trans(
                kind="guard", to=e, atom=atom.name, nodes=resolved.nodes, line=line))
        else:
            effect = self.effects.get(atom.name)
            self.nfa.add(s, Trans(
                kind="edge", to=e, atom=atom.name, classes=resolved.classes,
                effect=effect, line=line))
        return Fragment(s, e)

    def build_repeat(self, rep: Repeat) -> Fragment:
        lo, hi = rep.lo, rep.hi
        if lo == 0 and hi is None:  # *
            rs = self.new_state()
            re_ = self.new_state()
            inner = self.build(rep.inner)
            self.eps(rs, inner.start)
            self.eps(rs, re_)
            self.eps(inner.end, rs)
            return Fragment(rs, re_)
        if lo == 1 and hi is None:  # +
            rs = self.new_state()
            re_ = self.new_state()
            inner = self.build(rep.inner)
            self.eps(rs, inner.start)
            self.eps(inner.end, re_)
            self.eps(inner.end, inner.start)
            return Fragment(rs, re_)
        # 有限范围或 {n,}：展开为若干强制副本 + 可选/循环副本。
        if lo == 0:
            start = self.new_state()
            prev_end: int = start
        else:
            start = None
            prev_end = -1
        first_start: int | None = None
        for _ in range(lo):
            frag = self.build(rep.inner)
            if first_start is None:
                first_start = frag.start
            if start is None:
                start = frag.start
            else:
                self.eps(prev_end, frag.start)
            prev_end = frag.end
        if hi is None:  # {lo,}
            join = self.new_state()
            self.eps(prev_end, join)
            loop = self.build(rep.inner)
            self.eps(prev_end, loop.start)
            self.eps(loop.end, loop.start)
            self.eps(loop.end, join)
            return Fragment(start, join)  # type: ignore[return-value]
        for _ in range(hi - lo):
            opt = self.build(rep.inner)
            join = self.new_state()
            self.eps(prev_end, opt.start)
            self.eps(prev_end, join)
            self.eps(opt.end, join)
            prev_end = join
        return Fragment(start, prev_end)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# 配置集模拟
# ---------------------------------------------------------------------------

Config = tuple[int, frozenset[str]]


def closure(nfa: NFA, configs: set[Config], node: str | None) -> set[Config]:
    seen: set[tuple[int, frozenset[str]]] = set()
    out: set[Config] = set()
    stack = list(configs)
    while stack:
        cfg = stack.pop()
        if cfg in seen:
            continue
        seen.add(cfg)
        out.add(cfg)
        state, used = cfg
        for tr in nfa.out[state]:
            if tr.kind == "eps":
                stack.append((tr.to, used))
            elif tr.kind == "guard" and node is not None and tr.matches_node(node):
                stack.append((tr.to, used))
    return out


@dataclass
class BlockedEvent:
    position: int
    edge: Edge
    reason: str            # "excluded" | "once" | "no_match"
    detail: str
    atom: str = ""
    rule_declaration: str = ""


@dataclass
class StepResult:
    configs: set[Config]
    blocked: list[BlockedEvent]


def step_configs(
    nfa: NFA,
    configs: set[Config],
    edge: Edge,
    position: int,
    policy: ExclusionPolicy,
    realized: dict[str, set[tuple[str, str, str]]] | None = None,
) -> StepResult:
    raw: set[Config] = set()
    blocked: list[BlockedEvent] = []
    matched_any_transition = False
    for state, used in configs:
        for tr in nfa.out[state]:
            if tr.kind != "edge" or not tr.matches_edge(edge):
                continue
            matched_any_transition = True
            rules = policy.forbidden(edge, realized)
            if rules:
                blocked.append(BlockedEvent(
                    position=position, edge=edge, reason="excluded",
                    detail=f"边 {edge.describe()} 被排除规则命中：{rules[0].declaration}",
                    atom=tr.atom, rule_declaration=rules[0].declaration))
                continue
            if tr.effect and tr.effect in used:
                blocked.append(BlockedEvent(
                    position=position, edge=edge, reason="once",
                    detail=f"资格 {tr.effect!r} 在本趟行程中已经使用（once 声明不可重复验票），"
                           f"边 {edge.describe()} 不能再次消费该资格",
                    atom=tr.atom))
                continue
            new_used = used | (frozenset({tr.effect}) if tr.effect else frozenset())
            raw.add((tr.to, new_used))
    if not raw and matched_any_transition and not blocked:
        blocked.append(BlockedEvent(
            position=position, edge=edge, reason="once",
            detail="所有候选转移都因单次资格已用而关闭"))
    if not raw and not matched_any_transition:
        rules = policy.forbidden(edge, realized)
        if rules:
            blocked.append(BlockedEvent(
                position=position, edge=edge, reason="excluded",
                detail=f"边 {edge.describe()} 虽不属于当前模式位置，且被排除规则命中："
                       f"{rules[0].declaration}",
                rule_declaration=rules[0].declaration))
        else:
            blocked.append(BlockedEvent(
                position=position, edge=edge, reason="no_match",
                detail=f"边 {edge.describe()} 的道路类 {edge.cls!r} 不匹配当前模式位置允许的区段"))
    next_configs = closure(nfa, raw, edge.v) if raw else set()
    return StepResult(configs=next_configs, blocked=blocked)


def initial_configs(nfa: NFA, node: str) -> set[Config]:
    if nfa.start_state is None:
        raise CompileError("NFA 尚未设置 start_state")
    return closure(nfa, {(nfa.start_state, frozenset())}, node)


def nfa_start(nfa: NFA) -> int:
    return nfa.start_state if nfa.start_state is not None else 0


# ---------------------------------------------------------------------------
# 带解释的路径追踪（在固定路线上找一条接受路径）
# ---------------------------------------------------------------------------


@dataclass
class TraceStep:
    kind: str               # "guard" | "edge"
    atom: str
    description: str
    edge: Edge | None = None
    effect: str | None = None


@dataclass
class TraceResult:
    ok: bool
    steps: list[TraceStep]
    used: frozenset[str]
    reject: BlockedEvent | None = None


def find_trace(
    nfa: NFA,
    route: Route,
    policy: ExclusionPolicy,
    start_configs: set[Config] | None = None,
    realized=None,
    *,
    accept_state: int | None = None,
) -> TraceResult:
    """在固定路线上寻找一条从起始配置到接受状态的注释路径。

    ``start_configs`` 给定时用于在线余段：表示前缀回放后所处的配置集。
    """

    goal_state = accept_state if accept_state is not None else getattr(nfa, "accept_state", None)
    full_route = start_configs is None
    if start_configs is None:
        # 完整路线核对：从 NFA 原始起始状态出发，让搜索自己走过 ε 与节点守卫，
        # 这样首个命名站点守卫（如 Gate）也会进入追踪步骤。
        if nfa.start_state is None:
            raise CompileError("NFA 尚未设置 start_state")
        start_configs = {(nfa.start_state, frozenset())}
    # 搜索节点：(nfa state, 已消费边数 pos, used)
    visited: set[tuple[int, int, frozenset[str]]] = set()
    # 父指针用于重建注释步骤
    parent: dict[tuple[int, int, frozenset[str]], tuple[tuple[int, int, frozenset[str]], TraceStep | None]] = {}
    goal: tuple[int, int, frozenset[str]] | None = None

    start_keys = list(start_configs)
    stack: list[tuple[int, int, frozenset[str]]] = [
        (st, 0, used) for st, used in start_configs
    ]
    for key in stack:
        parent.setdefault(key, (key, None))

    def is_goal(key: tuple[int, int, frozenset[str]]) -> bool:
        st, pos, _ = key
        if pos != len(route.edges):
            return False
        if goal_state is not None:
            return st == goal_state
        # 未显式给接受状态时，任意在路线末端可达的状态都视为候选，由调用方保证。
        return True

    while stack:
        key = stack.pop()
        if key in visited:
            continue
        visited.add(key)
        st, pos, used = key
        if is_goal(key):
            goal = key
            break
        node_at_pos = route.nodes[pos] if pos < len(route.nodes) else route.nodes[-1]
        for tr in nfa.out[st]:
            if tr.kind == "eps":
                nxt = (tr.to, pos, used)
                if nxt not in visited:
                    parent.setdefault(nxt, (key, None))
                    stack.append(nxt)
            elif tr.kind == "guard":
                if tr.matches_node(node_at_pos):
                    nxt = (tr.to, pos, used)
                    step = TraceStep(
                        kind="guard", atom=tr.atom,
                        description=f"命名站点 {tr.atom} 锚定当前节点 {node_at_pos}"
                                    f"（真实身份 {node_at_pos}）")
                    if nxt not in visited:
                        parent.setdefault(nxt, (key, step))
                        stack.append(nxt)
            elif tr.kind == "edge" and pos < len(route.edges):
                edge = route.edges[pos]
                if not tr.matches_edge(edge):
                    continue
                if policy.forbidden(edge, realized):
                    continue
                if tr.effect and tr.effect in used:
                    continue
                new_used = used | (frozenset({tr.effect}) if tr.effect else frozenset())
                nxt = (tr.to, pos + 1, new_used)
                desc = f"按区段 {tr.atom} 走过 {edge.describe()}"
                if tr.effect:
                    desc += f"；使用验票资格 {tr.effect}"
                step = TraceStep(kind="edge", atom=tr.atom, description=desc,
                                 edge=edge, effect=tr.effect)
                if nxt not in visited:
                    parent.setdefault(nxt, (key, step))
                    stack.append(nxt)

    if goal is None:
        # 用集合模拟取一个最具体的阻断事件作为解释。
        sim = simulate_route(
            nfa, route, policy,
            None if full_route else start_configs,
            realized,
        )
        reject = sim.last_blocked
        return TraceResult(ok=False, steps=[], used=frozenset(), reject=reject)

    steps: list[TraceStep] = []
    cur = goal
    while True:
        par, step = parent[cur]
        if step is not None:
            steps.append(step)
        if par == cur:
            break
        cur = par
    steps.reverse()
    return TraceResult(ok=True, steps=steps, used=goal[2])


@dataclass
class Simulation:
    layers: list[set[Config]]
    blocked: list[BlockedEvent]
    last_blocked: BlockedEvent | None

    @property
    def final_configs(self) -> set[Config]:
        return self.layers[-1] if self.layers else set()


def simulate_route(
    nfa: NFA,
    route: Route,
    policy: ExclusionPolicy,
    start_configs: set[Config] | None = None,
    realized=None,
) -> Simulation:
    if start_configs is None:
        configs = initial_configs(nfa, route.nodes[0])
    else:
        configs = set(start_configs)
    layers = [configs]
    blocked_all: list[BlockedEvent] = []
    for i, edge in enumerate(route.edges):
        result = step_configs(nfa, configs, edge, i, policy, realized)
        blocked_all.extend(result.blocked)
        configs = result.configs
        layers.append(configs)
        if not configs:
            break
    return Simulation(layers=layers, blocked=blocked_all,
                      last_blocked=blocked_all[-1] if blocked_all else None)

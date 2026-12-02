"""把编译、路线核对、版本差异与行程交接汇总为现场可读报告。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .compiler import CompiledProgram, compile_package
from .diff import DiffReport, diff_revisions
from .model import Package, load_package
from .online import TriageReport, triage_package


# ---------------------------------------------------------------------------
# 钻取编排
# ---------------------------------------------------------------------------


def revision_chain(package: Package) -> list[int]:
    revs = {1}
    for change in package.scenario.get("changes", []) or []:
        try:
            revs.add(int(change.get("rev", 0)))
        except (TypeError, ValueError):
            continue
    return sorted(r for r in revs if r >= 1)


def run_probes(package: Package) -> list[dict[str, Any]]:
    probes_path = package.folder / "probes.json"
    if not probes_path.exists():
        return []
    spec = json.loads(probes_path.read_bytes().decode("utf-8"))
    results: list[dict[str, Any]] = []
    programs: dict[int, CompiledProgram] = {}
    for probe in spec.get("probes", []):
        rev = int(probe.get("rev", 0)) or None
        if rev not in programs:
            programs[rev] = compile_package(package, rev=rev)
        prog = programs[rev]
        statement = probe.get("statement", "pass")
        outcome = prog.check_nodes(
            list(probe["nodes"]), statement=statement,
            classes=probe.get("classes"),
        )[0]
        expected = bool(probe.get("expect"))
        results.append({
            "id": probe.get("id"),
            "label": probe.get("label", ""),
            "note": probe.get("note", ""),
            "rev": rev,
            "statement": statement,
            "nodes": probe["nodes"],
            "classes": probe.get("classes"),
            "allowed": outcome.allowed,
            "expected_allowed": expected,
            "matches_expectation": outcome.allowed == expected,
            "reason": outcome.reason,
            "explanation": outcome.explanation,
            "trace": [
                {"kind": t.kind, "atom": t.atom, "description": t.description,
                 "edge": t.edge.to_list() if t.edge else None, "effect": t.effect}
                for t in outcome.trace
            ],
        })
    return results


def build_drill(folder: str | Path) -> dict[str, Any]:
    package = load_package(folder)
    revs = revision_chain(package)
    latest_rev = revs[-1] if revs else None
    latest = compile_package(package, rev=latest_rev)
    triage = triage_package(package, rev=latest_rev)
    diffs: list[dict[str, Any]] = []
    for a, b in zip(revs, revs[1:]):
        diffs.append(diff_revisions(package, a, b).to_dict())
    probes = run_probes(package)
    return {
        "package": str(package.folder),
        "manifest_verified": package.manifest_verified,
        "source_sha256": package.source_sha256,
        "revision_chain": revs,
        "latest_rev": latest_rev,
        "artifact": latest.artifact(),
        "diffs": diffs,
        "triage": triage.to_dict(),
        "probes": probes,
        "all_probes_match": all(p["matches_expectation"] for p in probes) if probes else None,
    }


# ---------------------------------------------------------------------------
# 文本渲染（现场控制台 / Markdown）
# ---------------------------------------------------------------------------


def _line(char: str = "=", width: int = 72) -> str:
    return char * width


def render_drill_text(drill: dict[str, Any]) -> str:
    out: list[str] = []
    out.append(_line("="))
    out.append(f"联票路径语言 · 合成地图演练报告  package={drill['package']}")
    out.append(_line("="))
    out.append(f"交接字节指纹校验：{'通过（manifest sha256 一致）' if drill['manifest_verified'] else '无 manifest（按普通包读取）'}")
    out.append(f"source.txt sha256：{drill['source_sha256'][:16]}…")
    out.append(f"修订链：{drill['revision_chain']}；当前编译版本 rev={drill['latest_rev']}")
    art = drill["artifact"]
    out.append(f"当前地图指纹：{art['map_fingerprint'][:16]}…")
    if art.get("labels_absent_in_this_revision"):
        out.append(f"提示：源码引用了本修订暂无对应道路的标签 {art['labels_absent_in_this_revision']}（编译成立，匹配 0 条边，新路引入后自动满足）")

    out.append("")
    out.append(_line("-"))
    out.append("一、编译产物（针对当前地图的语句通行范围）")
    out.append(_line("-"))
    for st in art["statements"]:
        out.append(f"[{st['kind']}] {st['name']}（第 {st['line']} 行）：{st['raw']}")
        out.append(f"    可实现路线 {st['realized_route_count']} 条"
                   f"{'（枚举已截断）' if st['enumeration_truncated'] else ''}；"
                   f"涉及节点 {st['realized_nodes']}")
        for route in st["routes"][:8]:
            seq = " -> ".join(
                [route["nodes"][0]] + [f"[{e[2]}]{e[1]}" for e in route["edges"]]
            )
            # 上面的拼接缺少边起点信息，改为完整描述：
            parts = [route["nodes"][0]]
            for e, nxt in zip(route["edges"], route["nodes"][1:]):
                parts.append(f"--{e[2]}--> {nxt}")
            out.append("      · " + " ".join(parts))
        if st["realized_route_count"] > 8:
            out.append(f"      … 其余 {st['realized_route_count'] - 8} 条见 JSON 产物")

    out.append("")
    out.append("排除声明的地图级解析：")
    for rule in art["exclude_rules"]:
        edges = "；".join(f"{e[0]}->{e[1]}[{e[2]}]" for e in rule["concrete_excluded_edges"]) or "（未命中具体边）"
        out.append(f"  · 第 {rule['line']} 行 {rule['declaration']}")
        out.append(f"    范围={rule['scope']['name']}({rule['scope']['kind']})；命中精确道路：{edges}")
    for eff in art["once_effects"]:
        out.append(f"  · 单次资格：{eff['qualification']} 在 {eff['at']} 边进入目标节点时验票，每趟仅一次")
    if art["same_name_groups"]:
        out.append("同名站点组（身份不同，差异证明按节点 id）：")
        for display, ids in art["same_name_groups"].items():
            out.append(f"  · 显示名「{display}」= 真实节点 {ids}")

    out.append("")
    out.append(_line("-"))
    out.append("二、地图 / 版本通行范围差异（身份键：节点 id + 精确有向边）")
    out.append(_line("-"))
    for diff in drill["diffs"]:
        m = diff["map"]
        out.append(f"◆ {diff['title']}")
        if m["added_edges"]:
            out.append("  新增精确边：")
            for e in m["added_edges"]:
                out.append(f"    + {e[0]} -> {e[1]} [{e[2]}]")
        if m["removed_edges"]:
            out.append("  移除/闭路精确边：")
            for e in m["removed_edges"]:
                out.append(f"    - {e[0]} -> {e[1]} [{e[2]}]")
        for cb in m["closures_between"]:
            out.append(f"  闭路出处：{cb['citation']} 引用 {cb['closed_ref']}；影响边 {cb['affected_edges']}")
        for scope in diff["scopes"]:
            if scope["routes_added"] or scope["routes_removed"] or scope["namesake_notes"]:
                out.append(f"  语句 {scope['statement']} 的合规路线范围："
                           f"新增 {len(scope['routes_added'])} 条，消失 {len(scope['routes_removed'])} 条")
                for r in scope["routes_removed"]:
                    out.append("    消失路线：" + _route_oneline(r))
                for r in scope["routes_added"]:
                    out.append("    新增路线：" + _route_oneline(r))
            for note in scope["namesake_notes"]:
                out.append(f"    ⚠ 同名身份提示：{note}")
        if not m["added_edges"] and not m["removed_edges"] and not any(
                s["routes_added"] or s["routes_removed"] for s in diff["scopes"]):
            out.append("  地图边与各语句合规范围均无变化。")

    if drill["probes"]:
        out.append("")
        out.append(_line("-"))
        out.append("三、真实路线核对探针（probes.json）")
        out.append(_line("-"))
        for p in drill["probes"]:
            mark = "✓" if p["matches_expectation"] else "✗"
            verdict = "允许" if p["allowed"] else f"拒绝({p['reason']})"
            out.append(f"  [{mark}] {p['id']} rev{p['rev']} {p['statement']}：{verdict}"
                       f"（预期 {'允许' if p['expected_allowed'] else '拒绝'}）")
            out.append(f"      路线：{' -> '.join(p['nodes'])}  道路类：{p.get('classes')}")
            if p.get("note"):
                out.append(f"      说明：{p['note']}")
            if not p["allowed"] and p["explanation"]:
                for line in p["explanation"].splitlines()[:4]:
                    out.append("      " + line)

    out.append("")
    out.append(_line("-"))
    out.append("四、在途行程在线续接与现场交接（按实际走过的边）")
    out.append(_line("-"))
    tri = drill["triage"]
    out.append(f"当前 rev={tri['map_rev']}；可续：{tri['summary']['continuable']}；"
               f"需现场交接：{tri['summary']['needs_handover']}")
    for t in tri["trips"]:
        badge = "可续接" if t["status"] == "continuable" else "需现场交接"
        out.append(f"◆ 行程 {t['visit_id']} [{badge}] 当前节点 {t['current_node']} "
                   f"模式={t['mode']} 验票回执={t['receipt_check_spent']} "
                   f"回执与实际边一致={t['receipt_consistent_with_actual_edges']}")
        for c in t["continuations"]:
            out.append("  余段候选：" + _route_oneline({"nodes": c["nodes"], "edges": c["edges"]}))
            for tr in c["trace"]:
                out.append("      · " + tr["description"])
        for b in t["blockers"]:
            roads = "；".join(f"{e[0]}->{e[1]}[{e[2]}]" for e in b["edges"])
            out.append(f"  ✗ 阻断[{b['kind']}] {b['message']}")
            if b["citation"]:
                out.append(f"      出处：{b['citation']}")
            if roads:
                out.append(f"      精确道路：{roads}")
        for o in t["old_plan_recheck"]:
            out.append("  旧计划复检：" + o["note"])
        out.append("  结论：" + t["summary"])

    out.append("")
    out.append(_line("="))
    out.append("语义声明：身份一律使用节点 id 与精确边三元组；重新取导览不重置验票资格；"
               "余段只从实际前缀在当前地图上搜索。")
    out.append(_line("="))
    return "\n".join(out)


def _route_oneline(route: dict[str, Any]) -> str:
    parts = [route["nodes"][0]]
    for e, nxt in zip(route["edges"], route["nodes"][1:]):
        parts.append(f"--{e[2]}--> {nxt}")
    return " ".join(parts)


def render_triage_text(report: TriageReport) -> str:
    out: list[str] = []
    out.append(_line("="))
    out.append(f"在途行程在线核对与现场交接  package={report.package}  rev={report.rev}")
    out.append(_line("="))
    out.append(f"地图指纹：{report.map_fingerprint}")
    if report.source_sha256:
        out.append(f"source.txt sha256：{report.source_sha256[:16]}…")
    if report.compiler_warnings:
        out.append(f"编译提示（本修订暂无对应道路的标签）：{report.compiler_warnings}")
    out.append(f"核对语句：{report.statement}")
    d = report.to_dict()
    out.append(f"可续接：{d['summary']['continuable'] or '（无）'}")
    out.append(f"需现场交接：{d['summary']['needs_handover'] or '（无）'}")
    out.append("")
    for t in report.trips:
        badge = "可续接" if t.status == "continuable" else "需现场交接"
        out.append(_line("-"))
        out.append(f"◆ 行程 {t.visit_id} [{badge}] 当前节点 {t.current_node} "
                   f"模式={t.mode} 验票回执={t.receipt_check_spent} "
                   f"回执与实际边一致={t.receipt_consistent}")
        out.append("  实际前缀（节点序列解析出的具体边；平行边逐条列出）：")
        for p in t.prefix_resolutions:
            edges = " ".join(f"{e[0]}->{e[1]}[{e[2]}]" for e in p["edges"])
            flag = "存活" if p["replay_survives"] else "被否决"
            out.append(f"    · [{flag}] {edges}；前缀已用资格={p['check_used_by_prefix']}")
            for b in p["blocked"]:
                out.append(f"        阻断 {b['reason']}: {b['detail']}")
        for c in t.continuations:
            out.append("  可续余段：" + _route_oneline({"nodes": c.nodes, "edges": c.edges}))
            for tr in c.trace:
                out.append("      · " + tr["description"])
            out.append(f"      余段结束时资格状态：{c.check_used}（沿实际前缀携带，不重新发放）")
        for b in t.blockers:
            roads = "；".join(f"{e[0]}->{e[1]}[{e[2]}]" for e in b.edges)
            out.append(f"  ✗ 阻断[{b.kind}] {b.message}")
            if b.citation:
                out.append(f"      出处：{b.citation}")
            if roads:
                out.append(f"      确切道路：{roads}")
            if b.expected_atoms:
                out.append(f"      模式当前等待区段：{b.expected_atoms}")
        for o in t.old_plan:
            out.append("  旧计划复检：" + o.note)
        out.append("  结论：" + t.summary)
    out.append("")
    out.append(_line("="))
    out.append("规则：余段只从实际走过的边在当前地图上搜索；重新取导览不重置验票资格；"
               "身份键为节点 id 与精确边三元组。")
    out.append(_line("="))
    return "\n".join(out)


def write_drill_outputs(drill: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "drill-report.json"
    json_path.write_text(json.dumps(drill, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = directory / "drill-report.md"
    md_path.write_text("# 联票路径语言演练报告\n\n```\n" + render_drill_text(drill) + "\n```\n",
                        encoding="utf-8")
    return json_path, md_path

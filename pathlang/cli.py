"""``python3 -m pathlang`` 命令行：编译、核对、差异、行程交接、一键演练。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .compiler import compile_package
from .diff import diff_packages, diff_revisions
from .model import load_package
from .online import triage_package
from .report import build_drill, render_drill_text, render_triage_text, write_drill_outputs


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _parse_list(text: str | None, sep: str = ",") -> list[str] | None:
    if text is None:
        return None
    return [item.strip() for item in text.split(sep) if item.strip()]


def cmd_compile(args: argparse.Namespace) -> int:
    package = load_package(args.folder)
    prog = compile_package(package, rev=args.rev)
    artifact = prog.artifact()
    text = json.dumps(artifact, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"已写出针对 {args.folder} rev={prog.map.rev} 的编译产物：{args.out}")
    else:
        print(text)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    package = load_package(args.folder)
    prog = compile_package(package, rev=args.rev)
    nodes = _parse_list(args.nodes) or []
    classes = _parse_list(args.classes)
    outcomes = prog.check_nodes(nodes, statement=args.statement, classes=classes)
    if args.json:
        _print_json([o.to_dict() for o in outcomes])
    else:
        for o in outcomes:
            print(o.explanation)
            print("结论：", "允许 ✅" if o.allowed else f"拒绝 ❌（{o.reason}）")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    if args.other:
        report = diff_packages(args.folder, args.other)
        _print_json(report.to_dict())
        return 0
    package = load_package(args.folder)
    if args.from_rev is not None and args.to_rev is not None:
        report = diff_revisions(package, args.from_rev, args.to_rev)
        _print_json(report.to_dict())
        return 0
    # 默认：沿 changes 修订链逐段输出。
    from .report import revision_chain

    revs = revision_chain(package)
    combined = []
    for a, b in zip(revs, revs[1:]):
        combined.append(diff_revisions(package, a, b).to_dict())
    _print_json({"revision_chain": revs, "diffs": combined})
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    package = load_package(args.folder)
    overlay = None
    if getattr(args, "overlay", None):
        overlay = json.loads(Path(args.overlay).read_bytes().decode("utf-8"))
        print(f"已应用现场登记 overlay：{args.overlay}（内存合并，不改动交接字节）",
              file=sys.stderr)
    report = triage_package(package, rev=args.rev, statement=args.statement,
                             overlay=overlay)
    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "triage-report.json").write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out_dir / "triage-report.md").write_text(
            "# 在途行程交接报告\n\n```\n" + render_triage_text(report) + "\n```\n",
            encoding="utf-8")
        print(f"已写出 {out_dir/'triage-report.json'} 与 triage-report.md")
    if not args.json_only:
        print(render_triage_text(report))
    if args.json or args.json_only:
        _print_json(report.to_dict())
    return 0


def cmd_register(args: argparse.Namespace) -> int:
    """登记一次现场改线/新行程（overlay JSON），重新编译并输出交接分级。"""
    args.overlay = args.registration
    args.json_only = args.json
    args.json = False
    return cmd_triage(args)


def cmd_drill(args: argparse.Namespace) -> int:
    drill = build_drill(args.folder)
    text = render_drill_text(drill)
    if args.out:
        json_path, md_path = write_drill_outputs(drill, args.out)
        print(f"报告已写出：{json_path} / {md_path}\n")
    print(text)
    if drill.get("all_probes_match") is False:
        print("\n警告：存在与 probes.json 预期不一致的探针。", file=sys.stderr)
        return 4
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    package = load_package(args.folder)
    print(json.dumps({
        "folder": str(package.folder),
        "manifest_verified": package.manifest_verified,
        "source_sha256": package.source_sha256,
        "source_lines": len(package.source_text.splitlines()),
        "scenario_keys": sorted(package.scenario.keys()),
        "revisions": [c.get("rev") for c in package.scenario.get("changes", [])],
        "visits": [v.id for v in package.visits()],
        "names_registry": sorted(package.names.keys()),
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pathlang",
        description="景区联票路径语言：编译、真实路线核对、地图版本差异与在途行程交接核对（标准库实现）。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_compile = sub.add_parser("compile", help="把源码针对某地图修订编译为 JSON 产物")
    p_compile.add_argument("folder")
    p_compile.add_argument("--rev", type=int, default=None)
    p_compile.add_argument("--out", default=None)
    p_compile.set_defaults(func=cmd_compile)

    p_check = sub.add_parser("check", help="核对一条真实路线")
    p_check.add_argument("folder")
    p_check.add_argument("--nodes", required=True, help="逗号分隔的节点 id 序列，如 G,J,C,Y,OUT")
    p_check.add_argument("--classes", default=None, help="逗号分隔的每段道路类（平行边时精确选择）")
    p_check.add_argument("--statement", default="pass")
    p_check.add_argument("--rev", type=int, default=None)
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(func=cmd_check)

    p_diff = sub.add_parser("diff", help="版本修订差异或两个地图包差异（身份安全）")
    p_diff.add_argument("folder")
    p_diff.add_argument("other", nargs="?", default=None, help="第二个地图包目录（给出时做包对包差异）")
    p_diff.add_argument("--from", dest="from_rev", type=int, default=None)
    p_diff.add_argument("--to", dest="to_rev", type=int, default=None)
    p_diff.set_defaults(func=cmd_diff)

    p_triage = sub.add_parser("triage", help="重新编译并对在途行程做可续/交接分级")
    p_triage.add_argument("folder")
    p_triage.add_argument("--rev", type=int, default=None)
    p_triage.add_argument("--statement", default=None)
    p_triage.add_argument("--overlay", default=None,
                          help="现场登记 JSON（新增边/闭路/新行程），内存叠加不改原包")
    p_triage.add_argument("--out", default=None, help="写出 triage-report.json/.md 的目录")
    p_triage.add_argument("--json", action="store_true", help="在文本报告后追加 JSON")
    p_triage.add_argument("--json-only", action="store_true", help="只输出 JSON")
    p_triage.set_defaults(func=cmd_triage)

    p_register = sub.add_parser("register",
                                help="登记现场改线（registration JSON）后重新编译并分级既有行程")
    p_register.add_argument("folder")
    p_register.add_argument("registration", help="登记文件：{rev?, added?, closed?, visits?, ...}")
    p_register.add_argument("--rev", type=int, default=None)
    p_register.add_argument("--statement", default=None)
    p_register.add_argument("--out", default=None)
    p_register.add_argument("--json", action="store_true", help="只输出 JSON")
    p_register.set_defaults(func=cmd_register)

    p_drill = sub.add_parser("drill", help="一键运行编译/探针/差异/交接并输出中文报告")
    p_drill.add_argument("folder", nargs="?", default="examples")
    p_drill.add_argument("--out", default=None, help="报告输出目录（drill-report.json/.md）")
    p_drill.set_defaults(func=cmd_drill)

    p_info = sub.add_parser("info", help="查看交换包清单与指纹")
    p_info.add_argument("folder", nargs="?", default="examples")
    p_info.set_defaults(func=cmd_info)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # 现场工具需要把编译/核对错误清晰返回
        print(f"pathlang: 错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

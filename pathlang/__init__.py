"""景区联票路径语言的编译与在线核对工具（仅依赖 Python 标准库）。

公开入口：

* :func:`load_package` 读取交换包（含字节指纹校验与可选 names.json）。
* :func:`compile_package` 把源码针对特定地图修订编译为 :class:`CompiledProgram`。
* :meth:`CompiledProgram.check` / :meth:`CompiledProgram.check_nodes` 核对真实路线。
* :func:`diff_revisions` / :func:`diff_packages` 做身份安全的通行范围差异。
* :func:`triage_package` 对在途行程做余段搜索与现场交接分级。
* 命令行：``python3 -m pathlang drill examples``。
"""

from .model import (
    ClosureRef,
    Edge,
    Map,
    Package,
    Visit,
    build_map,
    load_package,
    load_visits,
)
from .language import Document, LanguageError, parse_document
from .engine import CompileError, Route, resolve_node_route
from .compiler import (
    CheckOutcome,
    CompiledProgram,
    CompiledStatement,
    compile_document,
    compile_package,
    load_and_compile,
)
from .diff import DiffReport, ScopeDelta, diff_packages, diff_revisions, diff_maps
from .online import TriageReport, TripVerdict, triage_package, triage_program
from .report import build_drill, render_drill_text

__version__ = "1.0.0"

__all__ = [
    "load_package",
    "compile_package",
    "compile_document",
    "load_and_compile",
    "CompiledProgram",
    "CompiledStatement",
    "CheckOutcome",
    "build_map",
    "load_visits",
    "Package",
    "Map",
    "Edge",
    "ClosureRef",
    "Visit",
    "Document",
    "LanguageError",
    "parse_document",
    "CompileError",
    "Route",
    "resolve_node_route",
    "diff_revisions",
    "diff_packages",
    "diff_maps",
    "DiffReport",
    "ScopeDelta",
    "triage_package",
    "triage_program",
    "TriageReport",
    "TripVerdict",
    "build_drill",
    "render_drill_text",
    "__version__",
]

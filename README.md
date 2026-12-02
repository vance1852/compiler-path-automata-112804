# 景区通行路径语言的自动机编译与现场改线

`examples/source.txt` 是场地方提交的演练源码，`examples/scenario.json` 保存合成地图、
设备回执与交接记录，`examples/manifest.json` 保存两个核心文件的字节指纹。引用均指
本地虚构地点和对象（节点代号为真实地图身份；`aliases` 的中文显示名可重用）。

本仓库在交接资料之上实现了 **Python 路径语言编译器 + 在线核对/交接工具**（仅标准库，
Python 3.11+），包名 `pathlang`。原有交接工具 `bundle.py` 与 `test_bundle.py`
保持不变且始终通过。

## 资料约定

- `edges` 依次为起点、终点、道路类；节点代号（如 `C`、`Y`、`G`）是真实地图身份。
  同一站点显示名可重用：`examples/scenario.json` 中 `C` 与 `Y` 的显示名都是
  “滨河检票”，但它们是两个不同现场路口，差异证明一律使用节点 id 与精确边三元组。
- 边的身份是精确有向三元组 `[u, v, road_class]`；同一对端点可有平行边
  （`G->J` 同时有 `Street` 与 `stairs`）。
- `changes[*]` 按 `rev` 累积：`closed` 是精确有向边引用（交接资料写成扁平
  `["X","OUT"]`，工具也兼容 `[["X","OUT"], ...]` 与带道路类的写法）；`added`
  是边三元组列表。
- `visits.walked` 是每趟确认走过的有序节点；`check_spent` 是验票资格回执；
  `modes` 给出 `one_way` / `can_divert`；顶层 `closures` 是逐行程的禁折返
  登记（`can_reverse: false` + `applies_to`）。
- `examples/names.json` 是**可选的名字登记 sidecar**（不参与 manifest 指纹）：
  把源码里的英文区段名 `Gate` 显式绑定到真实节点 `G`，并登记作用域
  `accessible = 全图`。`examples/probes.json` 是一组带预期的真实路线探针；
  `examples/registration-demo.json` 是一次现场登记 overlay 示例。

## 快速开始

根目录（本仓库）执行：

```bash
python3 -m unittest -v          # 交接指纹测试 + pathlang 全部 52 个测试
python3 bundle.py                # 资料清单与源行数（原有交接工具）
python3 bundle.py --source       # 查看原文

python3 -m pathlang drill examples --out pathlang-out   # 一键完整演练（中文报告 + JSON/MD）
python3 pathcheck.py drill examples                      # 等价的根目录便捷入口
```

`drill` 依次完成：针对修订链 `[1,2,3]` 编译语句 → 运行 `probes.json` 探针 →
逐版本身份安全差异 → 最新地图上的在途行程交接分级；`--out` 写出
`drill-report.json` 与 `drill-report.md`。

## 命令一览

```bash
# 1) 编译：把源码针对某地图修订编译成 map-specific 产物（自动机 + 范围实现 +
#    排除规则的具体边解析 + 闭路清单 + 指纹），输出 JSON；--out 可落盘。
python3 -m pathlang compile examples --rev 3 --out artifact.json

# 2) 核对一条真实路线。--nodes 为节点 id 序列；--classes 按间隔给出道路类，
#    平行边时用于精确选边；不给 --classes 时枚举全部平行边候选并分别判定。
python3 -m pathlang check examples \
  --nodes G,K,C,Y,OUT --classes Boardwalk,Check,Walk,Exit --rev 3
python3 -m pathlang check examples --nodes G,J,C,Y,OUT \
  --classes stairs,Check,Walk,Exit --rev 3          # → 拒绝：exclude 命中 G->J[stairs]

# 3) 差异：同一包的两个修订；或两个地图包目录对包比较。
python3 -m pathlang diff examples --from 1 --to 2
python3 -m pathlang diff examples --from 2 --to 3
python3 -m pathlang diff ../mapA ../mapB

# 4) 在线交接：重新编译最新地图，对 visits 中每趟实际前缀回放并搜索可续余段，
#    输出 continuable / needs_handover 分级与确切阻断声明、道路。
python3 -m pathlang triage examples --rev 3 --out pathlang-out

# 5) 现场登记新路线检查（overlay JSON：新增边/闭路/新行程），内存叠加后
#    重新编译并重新分级既有行程，不修改 manifest 保护的交接字节。
python3 -m pathlang register examples examples/registration-demo.json --json

# 6) 包清单与指纹。
python3 -m pathlang info examples
```

退出码：命令成功执行返回 `0`（路线“拒绝”是核对结论而非工具错误，结论在
JSON 的 `allowed` 字段）；输入/编译错误返回 `2`；`drill` 探针与预期不符返回 `4`。

## 路径语言语义（可解释）

- 行式语句：
  - `path <名> = <表达式>` 与 `zone <名> = <表达式>`：命名区段/路径定义；
  - `exclude <道路名> [in <作用域>]`：带范围的排除；无 `in` 时全局排除；
    作用域可以是 `names.json` 的 `scopes`（`all`/`classes`/`nodes`/`edges`）、
    保留名 `all/*`，或另一个 `zone/path` 名字（按该语句在地图上实现的边集生效）；
  - `once <资格> at <区段名>`：该边原子每趟行程最多消费一次资格
    （演练中即 `RequireCheck` 在 `Check` 类边进入目标节点时验票）。
- 表达式：`->` 连接（也容忍紧邻连接）；`(A | B)` 备选；后缀 `+`（≥1）、
  `*`（≥0，**空段合法**）、`?`（0/1）、`{n}`、`{n,}`、`{n,m}` 范围重复；
  `#` 注释；错误带行号、列与源码片段。
- 名字解析优先级：已定义的 `path/zone`（宏引用，支持前向与相互引用，含递归环）
  → `names.json` 站点绑定（`node/nodes` 为零消耗节点锚点，
  `edge_class/classes` 为道路匹配）→ 地图真实节点 id（节点锚点）→
  开放道路类标签。源码引用了当前修订还不存在的道路类（如 rev1 编译含
  `Ferry` 的 `zone east`）时编译成立、该原子匹配 0 条边并在产物中登记
  `labels_absent_in_this_revision`；新路引入后组合自动变为可满足。
- 编译产物是 Thompson NFA（命名定义共享子自动机片段、引用点 ε 接线，
  递归/互引对应有限 NFA，ε 闭包按不动点终止）。核对时在
  `(NFA 状态, 已用资格集合)` 配置集上模拟，输出带每一步原子/边/资格的
  追踪；拒绝时给出精确原因：`closed_edge`（版本闭路，附 changes 出处）、
  `excluded`（附 exclude 声明与精确边）、`once_violation`、
  `pattern_mismatch`、`incomplete`。
- 作用域实现：对每个语句在地图上枚举简单路线（长度/条数有上限并标记
  `truncated`），得到合规路线集合、涉及边与节点；差异比较的是
  **路线边三元组序列的集合**，因此同名显示名不会造成错误证明。

## 演练资料上的预期结论（工具自测已固化为测试）

- rev1 底图 `pass` 有 4 条合规路线：`G-J-C-X-OUT` 与 `G-K-C-X-OUT`
  （X 出口）以及对应的 `…-C-Y-OUT`（Y 出口）；`G->J` 的 `stairs`
  平行边被 `exclude stairs in accessible` 解析并排除。
- rev2 精确闭路 `X->OUT` 后，两条经 X 的路线从 `pass` 范围消失
  （差异逐条引用 `changes[rev=2]` 与边 `X->OUT[Exit]`）；rev3 新增
  `K->F[Ferry]`、`F->C[Walk]` 后，地图连通性改变、`zone east` 的
  `Ferry->Walk` 后段首次可沿 `K->F->C` 实现，但完整 `Street->Ferry->Walk`
  仍不连续；且轮渡组合绕过 `Check` 验票边，**不扩大 `pass` 的持票范围**
  （探针 P5 拒绝）。新增边抵达的是真实节点 `C`（显示名“滨河检票”），
  与同名节点 `Y` 的身份区分由差异报告的同名告警强制保留。
- 在途行程（rev3）：
  - `I1`（实际走过 `G-J-C-X`，回执已验票，`one_way`，且 `X` 登记
    `can_reverse=false`）：当前位置 X 的唯一前方边 `X->OUT` 已闭路、
    折返被登记禁止 → `needs_handover`，阻断精确到 `changes[rev=2]` 的
    `X->OUT[Exit]` 与 `scenario.closures` 的 X 禁折返登记；旧导览未行余段
    复检确认含已闭路边，**不能**用来证明可达。
  - `I2`（走过 `G-K-C`，已验票，`can_divert`）：从 C 找到余段
    `C-Y-Walk -> Y-OUT-Exit` → `continuable`；验票资格沿实际前缀携带，
    重新取导览不重置、不补发。
  - 若现场登记 overlay 新增 `X->Y[Walk]`（`examples/registration-demo.json`），
    重新编译后 `I1` 立即改判 `continuable`（余段 `X->Y->OUT`），
    `I2` 还会多出 `C-X-Y-OUT` 候选；若 overlay 改闭 `C->Y`，则 I2 转为
    需交接并给出闭路边。

## 作为库使用

```python
from pathlang import load_package, compile_package, triage_package, diff_revisions

pkg = load_package("examples")
prog = compile_package(pkg, rev=3)
print(prog.check_nodes(["G", "K", "C", "Y", "OUT"], "pass",
                       ["Boardwalk", "Check", "Walk", "Exit"])[0].allowed)
report = triage_package(pkg, rev=3)
print(report.to_dict()["summary"])
print(diff_revisions(pkg, 1, 2).to_dict())
```

测试位于 `tests/`（`python3 -m unittest -v` 从仓库根运行会同时发现
根目录 `test_bundle.py` 与 `tests/test_*.py`，共 52 个用例），覆盖解析、
范围/重复/空段/互引/递归、`once` 状态、排除作用域、平行边歧义、
身份安全差异与同名陷阱、在线续接与 overlay 重新分级、CLI 端到端。

## 检查交接

使用 Python 3.11 或更新版本，运行依赖为标准库。根目录执行 `python3 -m unittest -v`
检查输入及字节指纹与全部工具行为。运行 `python3 bundle.py` 查看资料清单和源行数，
运行 `python3 bundle.py --source` 查看原文。可以传入同结构的目录
（`python3 bundle.py <folder>`；`pathlang` 各命令的 `folder` 同理）。
`manifest.json` 保存 `source.txt` 与 `scenario.json` 的字节指纹；新增的
`names.json` / `probes.json` / `registration-demo.json` 是工具配套文件，
不改变交接指纹约定。

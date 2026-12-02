# 联票路径语言演练报告

```
========================================================================
联票路径语言 · 合成地图演练报告  package=examples
========================================================================
交接字节指纹校验：通过（manifest sha256 一致）
source.txt sha256：3481328cf2fafff0…
修订链：[1, 2, 3]；当前编译版本 rev=3
当前地图指纹：99014031fd838762…

------------------------------------------------------------------------
一、编译产物（针对当前地图的语句通行范围）
------------------------------------------------------------------------
[path] pass（第 1 行）：path pass = Gate -> (Street | Boardwalk)+ -> Check -> Walk* -> Exit
    可实现路线 2 条；涉及节点 ['C', 'G', 'J', 'K', 'OUT', 'Y']
      · G --Boardwalk--> K --Check--> C --Walk--> Y --Exit--> OUT
      · G --Street--> J --Check--> C --Walk--> Y --Exit--> OUT
[zone] east（第 4 行）：zone east = Street -> Ferry -> Walk
    可实现路线 0 条；涉及节点 []

排除声明的地图级解析：
  · 第 2 行 exclude stairs in accessible
    范围=accessible(all)；命中精确道路：G->J[stairs]
  · 单次资格：RequireCheck 在 Check 边进入目标节点时验票，每趟仅一次
同名站点组（身份不同，差异证明按节点 id）：
  · 显示名「滨河检票」= 真实节点 ['C', 'Y']

------------------------------------------------------------------------
二、地图 / 版本通行范围差异（身份键：节点 id + 精确有向边）
------------------------------------------------------------------------
◆ examples 修订 rev1 -> rev2
  移除/闭路精确边：
    - X -> OUT [Exit]
  闭路出处：changes[rev=2] 引用 ['X', 'OUT']；影响边 [['X', 'OUT', 'Exit']]
  语句 pass 的合规路线范围：新增 0 条，消失 2 条
    消失路线：G --Street--> J --Check--> C --Walk--> X --Exit--> OUT
    消失路线：G --Boardwalk--> K --Check--> C --Walk--> X --Exit--> OUT
    ⚠ 同名身份提示：显示名「滨河检票」对应多个真实节点身份：['C', 'Y']；本次范围变化触及 ['C']。差异按节点 id 与边三元组计算，不得把 C 的新连通性记到另一个同名路口 ['Y'] 上。
◆ examples 修订 rev2 -> rev3
  新增精确边：
    + F -> C [Walk]
    + K -> F [Ferry]
  语句 east 的合规路线范围：新增 0 条，消失 0 条
    ⚠ 同名身份提示：变更道路 F -> C [Walk] 触及同名站点 ['C']（显示名「滨河检票」，同组真实身份 ['C', 'Y']）；道路按精确三元组 ('F', 'C', 'Walk') 登记，不得按显示名把它归到组内其他节点。
  语句 pass 的合规路线范围：新增 0 条，消失 0 条
    ⚠ 同名身份提示：变更道路 F -> C [Walk] 触及同名站点 ['C']（显示名「滨河检票」，同组真实身份 ['C', 'Y']）；道路按精确三元组 ('F', 'C', 'Walk') 登记，不得按显示名把它归到组内其他节点。

------------------------------------------------------------------------
三、真实路线核对探针（probes.json）
------------------------------------------------------------------------
  [✓] P1-rev1-x-exit rev1 pass：允许（预期 允许）
      路线：G -> J -> C -> X -> OUT  道路类：['Street', 'Check', 'Walk', 'Exit']
      说明：底图上经 J-C-X 到 OUT 的完整票路（Street+Check+Walk+Exit）
  [✓] P2-y-branch-current rev3 pass：允许（预期 允许）
      路线：G -> K -> C -> Y -> OUT  道路类：['Boardwalk', 'Check', 'Walk', 'Exit']
      说明：经 C 检票后走 Y 分支到 OUT；Y 与 C 显示名同为「滨河检票」但是不同真实节点
  [✓] P3-stairs-excluded rev3 pass：拒绝(excluded)（预期 拒绝）
      路线：G -> J -> C -> Y -> OUT  道路类：['stairs', 'Check', 'Walk', 'Exit']
      说明：G->J 的 stairs 平行边命中 exclude stairs in accessible，必须拒绝并引用声明与精确边
      路线被排除声明否决：
        声明（第 2 行）：exclude stairs in accessible
        命中范围：accessible（all）
        精确道路：G -> J [stairs]（道路类 stairs）
  [✓] P4-x-closed-rev2 rev3 pass：拒绝(closed_edge)（预期 拒绝）
      路线：G -> J -> C -> X -> OUT  道路类：['Street', 'Check', 'Walk', 'Exit']
      说明：rev2 精确闭路 X->OUT 后，原 X 出口路线在当前地图不存在
      路线第 4 段使用了当前 rev3 已闭路的精确有向边：
        道路：X -> OUT [Exit]
        出处：changes[rev=2] 闭路引用 [X, OUT]
      该边不属于本修订的通行地图，任何路径语句都不能据此判定路线允许；请在当前地图上寻找余段或走现场交接。
  [✓] P5-ferry-bypass-no-check rev3 pass：拒绝(pattern_mismatch)（预期 拒绝）
      路线：G -> K -> F -> C -> Y -> OUT  道路类：['Boardwalk', 'Ferry', 'Walk', 'Walk', 'Exit']
      说明：rev3 新轮渡组合 K->F->C 绕过 Check 验票边，不满足 pass 的验票顺序
      路线在第 2 段 K -> F [Ferry] 偏离语句 'pass'：
        边 K -> F [Ferry] 的道路类 'Ferry' 不匹配当前模式位置允许的区段
        语句原文：path pass = Gate -> (Street | Boardwalk)+ -> Check -> Walk* -> Exit
  [✓] P6-east-needs-street-prefix rev3 east：拒绝(pattern_mismatch)（预期 拒绝）
      路线：K -> F -> C  道路类：['Ferry', 'Walk']
      说明：zone east 完整模式为 Street->Ferry->Walk；K->F->C 只实现其后两段，编译器不做同名/邻接模糊拼接
      路线在第 1 段 K -> F [Ferry] 偏离语句 'east'：
        边 K -> F [Ferry] 的道路类 'Ferry' 不匹配当前模式位置允许的区段
        语句原文：zone east = Street -> Ferry -> Walk

------------------------------------------------------------------------
四、在途行程在线续接与现场交接（按实际走过的边）
------------------------------------------------------------------------
当前 rev=3；可续：['I2']；需现场交接：['I1']
◆ 行程 I1 [需现场交接] 当前节点 X 模式=one_way 验票回执=True 回执与实际边一致=True
  ✗ 阻断[closed_edge] 前方道路 X -> OUT [Exit] 在当前 rev3 已闭路，游客无法沿该边继续；这是精确有向边变更。
      出处：changes[rev=2]
      精确道路：X->OUT[Exit]
  ✗ 阻断[no_reverse] 行程 I1 在节点 X（显示名 X）被登记为不可折返（can_reverse=false）；即使存在回头路也不能用折返续接。
      出处：scenario.closures: node=X, can_reverse=false, applies_to=I1
  旧计划复检：旧导览路线与实际前缀 ['G', 'J', 'C', 'X'] 一致；其未行余段在当前 rev3 有 1 条边已闭路。续接结论以当前地图实际搜索为准，不沿用旧计划。
  结论：I1 在 X 无法自助续接，需现场交接。 阻断类型：closed_edge, no_reverse 确切道路：X->OUT[Exit] 旧路线未行余段中已闭路：X->OUT[Exit]（不能据旧导览证明可达） 交接时请向游客出示上述声明出处与精确边，并由现场决定改线/ escort/退票。
◆ 行程 I2 [可续接] 当前节点 C 模式=can_divert 验票回执=True 回执与实际边一致=True
  余段候选：C --Walk--> Y --Exit--> OUT
      · 按区段 Walk 走过 C -> Y [Walk]
      · 按区段 Exit 走过 Y -> OUT [Exit]
  旧计划复检：旧导览路线与实际前缀 ['G', 'K', 'C'] 一致；其未行余段在当前 rev3 仍全部通行。续接结论以当前地图实际搜索为准，不沿用旧计划。
  旧计划复检：旧导览路线与实际前缀 ['G', 'K', 'C'] 一致；其未行余段在当前 rev3 有 1 条边已闭路。续接结论以当前地图实际搜索为准，不沿用旧计划。
  结论：I2 已到达 C（验票回执 check_spent=True），在当前 rev3 地图上找到 1 条可续余段；资格沿实际前缀携带，重新取导览不产生新验票资格。

========================================================================
语义声明：身份一律使用节点 id 与精确边三元组；重新取导览不重置验票资格；余段只从实际前缀在当前地图上搜索。
========================================================================
```

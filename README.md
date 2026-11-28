# 景区通行路径语言的自动机编译与现场改线

examples/source.txt 是场地方提交的演练源码。examples/scenario.json 保存合成场景、设备回执及交接记录。引用均指本地虚构地点和对象。

## 资料约定

edges 依次为起点、终点、道路类，节点代号为真实地图身份。同一站点显示名可重用。闭路变更是精确有向边。visits.walked 是每趟确认走过的有序节点。Check 表示在进入相应目标节点时实际使用验票资格。

## 检查交接

使用 Python 3.11 或更新版本，依赖为标准库。根目录执行 `python3 -m unittest -v` 检查输入及字节指纹。运行 `python3 bundle.py` 查看资料清单和源行数，运行 `python3 bundle.py --source` 查看原文。可以传入同结构的目录。manifest.json 保存源码与场景的字节指纹。

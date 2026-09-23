"""近似重复调用（churn）软熔断的测试。

═══ 它守的是什么缺陷（2026-09-23）═══

`loop.py` 的精确熔断用 `name + "::" + json.dumps(args)` 做签名，
**只要参数有一丁点不同就不算重复**。于是：

    Read(offset=1) → Read(offset=50) → Read(offset=80) → Read(offset=120)

四次都在读同一个文件，精确计数最多只到 1，熔断**一次都不触发**。
模型靠挪 offset 就能无限 churn，每轮真烧 token，而成本/轮次上限要等
几百轮才拦（钝的后备）。本测试锁死新防线能在**第 5 次提醒、第 8 次截断**。

★ 核心测试设计原则：既要证明"该抓的抓住了"，也要证明"不该抓的没误伤"
  ——分片读大文件是**正当行为**（系统提示词第 9 条专门教模型分页读），
  所以前 4 次必须放行。只测"能触发"而不测"不误伤"，会把正常分页读打死。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import churn_guard as CG  # noqa: E402

_p = 0
_f = 0


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


# ══════════════════════════════════════════════════════════════════
print("[1] 目标归一化：分页参数变化 → 同一个目标")
# ══════════════════════════════════════════════════════════════════
t1 = CG.target_of("Read", {"path": "src/app.py", "offset": 1, "limit": 100})
t2 = CG.target_of("Read", {"path": "src/app.py", "offset": 999, "limit": 50})
check("★ offset/limit 不同 → 归一为同一个目标", t1 == t2, (t1, t2))
check("目标里含路径（看得出在动哪个文件）", "src/app.py" in (t1 or ""), t1)

t3 = CG.target_of("Read", {"path": "src/other.py", "offset": 1, "limit": 100})
check("★ 不同文件 → 不同目标（不误判）", t1 != t3, (t1, t3))

# Bash：抹掉数字，抓"同一命令换切片"
b1 = CG.target_of("Bash", {"command": "sed -n '1,50p' f.txt"})
b2 = CG.target_of("Bash", {"command": "sed -n '50,100p' f.txt"})
check("★ Bash 命令里的数字被归一（同一命令换切片视为同目标）", b1 == b2, (b1, b2))
b3 = CG.target_of("Bash", {"command": "ls -la"})
check("不同命令 → 不同目标", b1 != b3, (b1, b3))

check("Grep 按 pattern 归一",
      CG.target_of("Grep", {"pattern": "foo"}) == CG.target_of("Grep", {"pattern": "foo", "path": "x"}))
check("无目标参数 → 返回 None（交给精确熔断，不瞎猜）",
      CG.target_of("Read", {}) is None, CG.target_of("Read", {}))
check("未知工具 → 返回 None（不瞎猜）",
      CG.target_of("SomeTool", {"a": 1}) is None)
check("args 不是 dict → 安全返回 None", CG.target_of("Read", None) is None)


# ══════════════════════════════════════════════════════════════════
print("[2] ★ 前 4 次必须放行（正常分页读不许被误伤）")
# ══════════════════════════════════════════════════════════════════
g = CG.ChurnGuard()
levels = []
for off in (1, 50, 80, 120):
    lvl, _info = g.observe("Read", {"path": "a.py", "offset": off, "limit": 100})
    levels.append(lvl)
check("★ 前 4 次分片读同一文件 → 全部不作声（不误伤正当分页）",
      all(l == "" for l in levels), levels)


# ══════════════════════════════════════════════════════════════════
print("[3] ★ 第 5 次软提醒、第 8 次硬截断")
# ══════════════════════════════════════════════════════════════════
g = CG.ChurnGuard()
results = []
for i, off in enumerate(range(1, 10 * 40, 40)):
    lvl, info = g.observe("Read", {"path": "a.py", "offset": off, "limit": 100})
    results.append((off, lvl, (info or {}).get("count")))
first_warn = next((r for r in results if r[1] == "warn"), None)
first_hard = next((r for r in results if r[1] == "hard"), None)
check(f"★ 第 {CG.WARN_AT} 次出现软提醒",
      first_warn is not None and first_warn[2] == CG.WARN_AT, first_warn)
check(f"★ 第 {CG.HARD_AT} 次出现硬截断",
      first_hard is not None and first_hard[2] == CG.HARD_AT, first_hard)
check("★ 提醒出现在截断之前（先温和后强硬）",
      first_warn and first_hard and first_warn[2] < first_hard[2], (first_warn, first_hard))


# ══════════════════════════════════════════════════════════════════
print("[4] ★ 换目标必须把计数清零（不许跨目标累计）")
# ══════════════════════════════════════════════════════════════════
g = CG.ChurnGuard()
for off in (1, 50, 80, 120):
    g.observe("Read", {"path": "a.py", "offset": off})
lvl, info = g.observe("Read", {"path": "b.py", "offset": 1})
check("★ 换文件 → 计数从 1 重新开始", (info or {}).get("count") == 1, info)
check("换文件后不作声", lvl == "", lvl)

# 交替读两个文件：永远不该触发（真·多目标探索）
g = CG.ChurnGuard()
trig = []
for i in range(20):
    p = "a.py" if i % 2 == 0 else "b.py"
    lvl, _ = g.observe("Read", {"path": p, "offset": i * 10})
    if lvl:
        trig.append((i, p, lvl))
check("★ 两个文件交替读 20 次 → 一次都不触发（不误判多目标探索）",
      not trig, trig)

# 换工具也算换目标
g = CG.ChurnGuard()
for off in (1, 50, 80):
    g.observe("Read", {"path": "a.py", "offset": off})
lvl, info = g.observe("Grep", {"pattern": "def foo"})
check("★ 从 Read 切到 Grep → 计数重置", (info or {}).get("count") == 1, info)


# ══════════════════════════════════════════════════════════════════
print("[5] 无法归一的调用不应影响计数链")
# ══════════════════════════════════════════════════════════════════
g = CG.ChurnGuard()
for off in (1, 50, 80, 120):
    g.observe("Read", {"path": "a.py", "offset": off})
# 一条无法归一的调用（无 path）
lvl0, info0 = g.observe("Read", {})
check("无法归一 → 不作声", lvl0 == "", lvl0)
lvl1, info1 = g.observe("Read", {"path": "a.py", "offset": 160})
check("★ 中间夹了无法归一的调用 → 比较链被切断（不误判为连续 5 次）",
      (info1 or {}).get("count") == 1, info1)


# ══════════════════════════════════════════════════════════════════
print("[6] 文案：提醒与截断都必须可执行、不指责")
# ══════════════════════════════════════════════════════════════════
w = CG.warn_text("Read::a.py", 5)
h = CG.hard_text("Read::a.py", 8)
check("软提醒含目标标识", "Read::a.py" in w and "5" in w, w[:120])
check("★ 软提醒给了两条出路（够了就总结 / 不够就换角度）",
      "直接输出" in w and "换" in w, w[:200])
check("★ 软提醒明确点名「挪偏移量」这个反模式", "偏移" in w, w[:200])
check("硬截断含目标标识与次数", "Read::a.py" in h and "8" in h, h[:120])
check("★ 硬截断要求立即改变策略", "必须立即改变策略" in h, h[:200])
check("★ 硬截断禁止「碰运气」式重试", "碰运气" in h, h[:200])


# ══════════════════════════════════════════════════════════════════
print("[7] 状态不共享（并发安全的前提）")
# ══════════════════════════════════════════════════════════════════
g1 = CG.ChurnGuard()
g2 = CG.ChurnGuard()
for off in (1, 50, 80, 120):
    g1.observe("Read", {"path": "a.py", "offset": off})
lvl, info = g2.observe("Read", {"path": "a.py", "offset": 1})
check("★ 两个实例状态互不影响（不会跨会话/子 Agent 污染）",
      (info or {}).get("count") == 1 and lvl == "", info)

check("reset() 后计数归零",
      (lambda gg: (gg.reset(), gg.observe("Read", {"path": "a.py", "offset": 1})[1]["count"] == 1)[1])(CG.ChurnGuard()))


# ══════════════════════════════════════════════════════════════════
print("[8] 阈值参数保护（防把 warn/hard 配反）")
# ══════════════════════════════════════════════════════════════════
g = CG.ChurnGuard(warn_at=10, hard_at=3)   # 故意配反
check("★ hard_at <= warn_at 时自动纠正（hard 必须晚于 warn）",
      g.hard_at > g.warn_at, (g.warn_at, g.hard_at))
g = CG.ChurnGuard(warn_at=0, hard_at=0)
check("★ 非法阈值被兜底（不小于 2）", g.warn_at >= 2 and g.hard_at > g.warn_at,
      (g.warn_at, g.hard_at))


# ══════════════════════════════════════════════════════════════════
print("[9] 源码守卫：必须真的接进 loop.py，且不许静默")
# ══════════════════════════════════════════════════════════════════
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "agent", "loop.py"), encoding="utf-8").read()
check("loop.py 引入了 churn_guard", "from . import churn_guard" in _src)
check("★ 真的调用了 observe", "_churn.observe(" in _src)
check("★ 保留了原有的精确熔断（不是替换掉）", "重复调用熔断触发" in _src)
check("★ 硬熔断会 emit notice（不许静默）",
      "系统已熔断并要求其更换方法" in _src)
check("★ 软提醒会 emit notice（不许静默）", "已提醒它收敛" in _src)
check("★ 检测失败必须 _log（不许静默吞异常）",
      "[churn] 近似重复检测失败" in _src)
check("★ 硬熔断会 _log 留痕", "[churn] 近似重复硬熔断" in _src)
# 硬截断必须真的截短输出（防止"只发通知但不瘦身"）
check("★ 硬熔断真的截断了输出（[:300] + 文案）",
      "out = (out or \"\")[:300] + churn_guard.hard_text(" in _src
      or "):300] + churn_guard.hard_text(" in _src)
# 顺序：软熔断应在精确熔断之后（两道防线相邻，便于一起维护）
_i_rep = _src.find("重复调用熔断触发")
_i_churn = _src.find("_churn.observe(")
check("★ 新防线紧挨在精确熔断之后", 0 < _i_rep < _i_churn, (_i_rep, _i_churn))


# ══════════════════════════════════════════════════════════════════
print("[10] ★★ 边界：写操作永不参与（防把正常编辑误判成 churn）")
# ══════════════════════════════════════════════════════════════════
# 这是**修出来的真实误报**：Edit 的目标参数只有 path，而"对同一个文件
# 改 5 处"是完全正当的编辑行为（大重构常这样）。第一版把 Edit/Write 也
# 纳入了 _TARGET_KEYS，实测同文件第 5 次编辑就误报 warn。
for _tool in ("Edit", "MultiEdit", "Write", "DeleteFile", "GitCommit",
              "TodoWrite", "TaskUpdate", "Memory", "Skill", "SubAgent"):
    check(f"★ {_tool} 永不参与（target_of 返回 None）",
          CG.target_of(_tool, {"path": "x.py", "query": "y", "name": "z"}) is None,
          CG.target_of(_tool, {"path": "x.py"}))

g = CG.ChurnGuard()
fired = []
for i in range(20):
    lvl, _info = g.observe("Edit", {"path": "src.py",
                                    "old_string": f"f{i}", "new_string": f"g{i}"})
    if lvl:
        fired.append((i + 1, lvl))
check("★★ 同一文件连续 20 次编辑 → 一次都不触发（大重构不被误伤）",
      not fired, fired)

g = CG.ChurnGuard()
fired = []
for i in range(20):
    lvl, _info = g.observe("Write", {"path": "out.txt", "content": f"v{i}"})
    if lvl:
        fired.append((i + 1, lvl))
check("★★ 同一文件连续 20 次覆盖写 → 一次都不触发", not fired, fired)

# 写操作还必须把读操作的计数链**切断**（中间改过文件 = 情况变了）
g = CG.ChurnGuard()
for off in (1, 50, 80, 120):
    g.observe("Read", {"path": "a.py", "offset": off})
g.observe("Edit", {"path": "a.py", "old_string": "x", "new_string": "y"})
lvl, info = g.observe("Read", {"path": "a.py", "offset": 160})
check("★ 读到一半改了文件 → 读计数重置（改动后情况已不同）",
      (info or {}).get("count") == 1 and lvl == "", info)


print()
print(f"{_p} passed, {_f} failed")
sys.exit(0 if _f == 0 else 1)

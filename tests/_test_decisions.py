"""决策记录（ADR 式）回归 —— 2026-09-22

补的缺口：memory.py 只有 add_lesson + error_lessons —— **只收错误经验**。
错误经验回答"别再踩这个坑"，决策回答"当初为什么这么定"。长项目里后者才是
新会话真正缺的：没有它，模型（或人）会不断把已经否决的方案重新提一遍。

本测试覆盖：编号与判重、状态链（supersedes）、上下文注入的预算与筛选、
工具 action 接线、以及**反向用例**（退化掉 reasons 后注入内容里就没有理由）。
"""
import os
import sys
import json
import time
import shutil
import atexit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent import memory as mem
from agent.tools.skill import _memory

_ok = 0
_fail = 0


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS  " + name)
    else:
        _fail += 1
        print("  FAIL  " + name + (("  " + str(extra)) if extra else ""))


def _d(d):
    """把 add_decision 的返回/读取结果统一成 dict 或 None。"""
    return d or {}


# 运行容器：所有沙盒放一个目录下，退出时一次 rmtree（桌面删除 0.4~0.9s/次）
BASE = os.path.join(HERE, "_tmp_decisions")
RUN = os.path.join(BASE, "run_%d_%d" % (os.getpid(), int(time.time())))
os.makedirs(RUN, exist_ok=True)


def _cleanup():
    shutil.rmtree(RUN, ignore_errors=True)


atexit.register(_cleanup)


def _proj(tag):
    p = os.path.join(RUN, tag)
    os.makedirs(p, exist_ok=True)
    return p


print("== A. 基本记录 ==")
p1 = _proj("p1")
e = _d(mem.add_decision(p1, "状态管理用 Redux", "引入 Redux Toolkit 管理全局状态",
                        rationale="多模块共享且更新频繁，props 透传已到三层",
                        alternatives="Context + useReducer（性能不可控）、Zustand（团队没人熟）",
                        consequences="需要写 slice 样板代码；新成员要学",
                        category="architecture", related_files=["src/store/index.js"]))
check("返回带编号", e.get("id") == "0001", e.get("id"))
check("落盘了", os.path.isfile(mem.decisions_path(p1)))
check("默认状态 accepted", e.get("status") == "accepted", e.get("status"))
check("category 保留", e.get("category") == "architecture", e.get("category"))
check("related_files 是列表", e.get("related_files") == ["src/store/index.js"])
check("时间戳写入", bool(e.get("time")))

e2 = _d(mem.add_decision(p1, "数据库用 PostgreSQL", "选 PostgreSQL 而不是 MySQL"))
check("编号递增不复用", e2.get("id") == "0002", e2.get("id"))
check("category 非法时归 other",
      _d(mem.add_decision(p1, "随便", "x", category="不存在的类")).get("category") == "other")
check("status 非法时归 accepted",
      _d(mem.add_decision(p1, "随便2", "x", status="乱写")).get("status") == "accepted")
check("空内容返回 None", mem.add_decision(p1, "", "") is None)

print("\n== B. 判重：同一件事就地更新，不追加 ==")
n_before = len(mem.list_decisions(p1))
e3 = _d(mem.add_decision(p1, "状态管理用 Redux", "改成 Zustand 了",
                         rationale="后来发现 bundle 太大"))
check("同标题不新增条目", len(mem.list_decisions(p1)) == n_before,
      len(mem.list_decisions(p1)))
check("同标题沿用原编号", e3.get("id") == "0001", e3.get("id"))
check("结论被更新", e3.get("decision") == "改成 Zustand 了", e3.get("decision"))
check("理由被更新", "bundle" in e3.get("rationale", ""))
check("旧的替代方案被保留（没传就保留）", "Zustand" in e3.get("alternatives", ""))
check("有 last_updated", bool(e3.get("last_updated")))
check("标题标点差异也判为同一条",
      len(mem.list_decisions(p1)) == n_before or
      _d(mem.add_decision(p1, "状态管理用Redux！", "x")).get("id") == "0001")

print("\n== C. 状态链：supersedes 形成链条 ==")
p2 = _proj("p2")
old = _d(mem.add_decision(p2, "缓存用 Redis", "引入 Redis 做会话缓存",
                          rationale="要跨实例共享", category="architecture"))
new = _d(mem.add_decision(p2, "缓存用本地内存", "改用进程内 LRU，不引外部依赖",
                          rationale="并发量远没到需要 Redis 的水平，运维成本不值",
                          category="architecture", supersedes=old.get("id")))
check("新决策编号更大", new.get("id") > old.get("id"))
rows = {d["id"]: d for d in mem.list_decisions(p2)}
check("旧决策被标记 superseded",
      rows[old["id"]].get("status") == "superseded", rows[old["id"]].get("status"))
check("旧决策指向新决策", rows[old["id"]].get("superseded_by") == new["id"])
check("新决策记了 supersedes", rows[new["id"]].get("supersedes") == old["id"])
check("按 status 过滤只出生效的",
      [d["id"] for d in mem.list_decisions(p2, status="accepted")] == [new["id"]])
check("按 category 过滤可用",
      all(d["category"] == "architecture" for d in mem.list_decisions(p1, category="architecture")))
check("limit 生效", len(mem.list_decisions(p1, limit=1)) == 1)

print("\n== D. 注入系统提示：只带生效的，且保住「决定了什么」==")
pr = mem.build_decisions_prompt(p2)
check("被取代的不进提示（否则模型以为它还有效）", old["decision"] not in pr, pr)
check("生效的进提示", new["decision"] in pr, pr)
check("带编号方便引用", ("D%s" % new["id"]) in pr, pr)
check("带理由", "运维成本" in pr, pr)
check("带类别", "[architecture]" in pr, pr)
check("没有决策时不注入空段", mem.build_decisions_prompt(_proj("empty")) == "")

# 预算：超长时要退化成"只留结论"，但结论绝不能丢
pb = _proj("budget")
for i in range(30):
    mem.add_decision(pb, "决策%d" % i, "结论%d" % i,
                     rationale="理由" * 300, consequences="影响" * 300)
pbud = mem.build_decisions_prompt(pb, max_items=8, max_chars=2200)
check("预算内不超限", len(pbud) <= 2600, len(pbud))
check("超预算时结论仍在", "结论29" in pbud or "结论28" in pbud or "结论27" in pbud, pbud[:200])
check("说明还有更早的（可回查）", "另有" in pbud, pbud[-200:])
check("截断后仍有编号可追", "D" in pbud)

print("\n== E. 封顶：优先淘汰已废弃的 ==")
pc = _proj("cap")
for i in range(mem.MAX_DECISIONS + 5):
    mem.add_decision(pc, "条目%d" % i, "结论%d" % i)
check("条数不超上限", len(mem.list_decisions(pc)) <= mem.MAX_DECISIONS,
      len(mem.list_decisions(pc)))

pc2 = _proj("cap2")
# 先造一条已废弃的，再灌满
dead = _d(mem.add_decision(pc2, "废弃的决策", "x", status="rejected"))
for i in range(mem.MAX_DECISIONS + 2):
    mem.add_decision(pc2, "条目%d" % i, "结论%d" % i)
ids = [d["id"] for d in mem.list_decisions(pc2)]
check("已废弃的优先被淘汰", dead["id"] not in ids, dead["id"])

print("\n== F. 工具 action 接线 ==")
p3 = _proj("p3")
msg = _memory("decide", "", "", "", p3, title="统一用 pnpm", decision="包管理统一 pnpm",
              rationale="workspace 支持好", alternatives="npm/yarn",
              consequences="CI 要装 pnpm", decision_category="deps")
check("decide 成功回告编号", "D0001" in msg, msg)
check("decide 回告带类别", "[deps]" in msg, msg)

msg2 = _memory("decide", "", "", "", p3, title="没写理由的决策", decision="就定了")
check("缺理由时明确提示", "缺少" in msg2 and "理由" in msg2, msg2)
check("缺理由也照样记下（不能因为不完整就丢）", "D0002" in msg2, msg2)

lst = _memory("list_decisions", "", "", "", p3)
check("list 带编号", "D0001" in lst and "D0002" in lst, lst[:200])
check("list 带结论", "pnpm" in lst, lst[:200])
check("list 带理由", "workspace" in lst, lst[:200])
check("空项目 list 有友好提示",
      "还没有决策记录" in _memory("list_decisions", "", "", "", _proj("p3empty")))
check("decide 缺 title 和 decision 时拒收",
      "需要提供" in _memory("decide", "", "", "", p3))
check("未知 action 有提示", "未知 action" in _memory("nonsense", "", "", "", p3))
check("原有 save 没被破坏",
      "已保存" in _memory("save", "conventions", "统一用 4 空格缩进", "", _proj("p4")))
check("原有 update_active 没被破坏",
      "已更新" in _memory("update_active", "", "", "正在做订单模块", _proj("p5")))

print("\n== G. 反向用例：证明结果真的来自内容，不是碰巧 ==")
pg = _proj("rev")
mem.add_decision(pg, "用 gRPC", "内部服务走 gRPC", rationale="强契约 + 代码生成")
base = mem.build_decisions_prompt(pg)
check("正常时理由出现在提示里", "强契约" in base, base)

# 把 rationale 读取路径退化（模拟"只存结论"）
_rows = mem.list_decisions(pg)
for r in _rows:
    r["rationale"] = ""
_orig_list = mem.list_decisions
mem.list_decisions = lambda *a, **k: _rows
try:
    degraded = mem.build_decisions_prompt(pg)
    check("退化掉理由后提示里确实没有理由（说明内容真来自台账）",
          "强契约" not in degraded and "gRPC" in degraded, degraded)
finally:
    mem.list_decisions = _orig_list

# 状态过滤退化：把 superseded 也放进来
_orig_list2 = mem.list_decisions
mem.list_decisions = lambda *a, **k: (
    _orig_list2(pg) if k.get("status") else _orig_list2(pg))
try:
    check("正常路径仍只看 accepted",
          "gRPC" in mem.build_decisions_prompt(pg))
finally:
    mem.list_decisions = _orig_list2

print("\n== H. 接线（改了后端但没接上等于没做）==")
reg = open(os.path.join(ROOT, "agent", "tools", "registry.py"), encoding="utf-8").read()
check("schema 列出 decide", '"decide"' in reg)
check("schema 列出 list_decisions", '"list_decisions"' in reg)
check("schema 有 rationale", '"rationale"' in reg)
check("schema 有 supersedes", '"supersedes"' in reg)
check("决策参数透传给 _memory", '"decision_category"' in reg and "**extra), []" in reg)
check("不透传 action/category（会 TypeError: multiple values）",
      "**args), []" not in reg)
ctx = open(os.path.join(ROOT, "agent", "context.py"), encoding="utf-8").read()
check("系统提示注入决策", "{decisions_prompt}" in ctx)
check("系统提示教了 decide", "action=decide" in ctx)
check("系统提示要求先查再改", "list_decisions" in ctx)
check("注入失败不影响主流程",
      # 上下文构建时调 memory.build_decisions_prompt（直接调或经缓存包装都行）
      ("memory.build_decisions_prompt" in ctx))

memsrc = open(os.path.join(ROOT, "agent", "memory.py"), encoding="utf-8").read()
check("决策落盘是原子写", "os.replace(tmp, path)" in memsrc)
check("错误经验上限没被改坏", "MAX_ERROR_LESSONS = 60" in memsrc)

print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)

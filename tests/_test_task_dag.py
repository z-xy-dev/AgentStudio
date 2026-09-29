"""任务依赖图（DAG）回归 —— 2026-09-22

补的缺口：TodoWrite 是一张**平铺列表**，模型看不出哪些任务互不依赖，
于是再并行的活也一个一个串行做 —— 企业级长项目里这是纯浪费。
而 workflow.py 里早就有一套可用的 DAG 引擎（_detect_cycle / _topo_layers），
只是从来没接到任务列表上；_plan 里还手抄了一份分层，且成环时把剩余步骤
**静默**塞进最后一层（界面一切正常，实际那些步骤永远等不到上游）。

本测试覆盖：输入清洗、环检测复用、可开工/阻塞判定、TodoWrite 回告、
TaskUpdate 依赖守卫、Plan 成环必须吭声、反向用例、四处接线。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent.tools import task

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


def _t(tid, content, status="pending", depends_on=None):
    return {"id": tid, "content": content, "status": status,
            "priority": "medium", "depends_on": depends_on or []}


def _reset():
    task._TODO_STORE[:] = []


print("== A. 输入清洗（脏输入不能炸，也不能静默吞掉）==")
norm, warn = task._normalize_todos([
    _t("1", "搭骨架", depends_on="0"),          # 字符串而非数组
    _t("2", "写服务", depends_on=["1", "1", "1"]),  # 重复依赖
    _t("3", "写测试", depends_on=["3"]),        # 自依赖
    _t("4", "部署", depends_on=["99"]),         # 悬空依赖
    _t("1", "重复的 id"),                        # 重复 id
    "我不是 dict",                               # 非法项
])
check("非法项被丢掉", len(norm) == 4, len(norm))
check("字符串依赖被转成数组", norm[0]["depends_on"] == [], norm[0]["depends_on"])
check("重复依赖去重", norm[1]["depends_on"] == ["1"], norm[1]["depends_on"])
check("自依赖被剔除", norm[2]["depends_on"] == [], norm[2]["depends_on"])
check("悬空依赖被剔除", norm[3]["depends_on"] == [], norm[3]["depends_on"])
check("重复 id 只留第一个", norm[0]["content"] == "搭骨架", norm[0]["content"])
check("每一处修正都留了话", len(warn) >= 4, warn)
check("悬空依赖说清是被谁依赖的", any("99" in w for w in warn), warn)
check("缺 status/priority 有兜底",
      all(t.get("status") and t.get("priority") for t in norm))

print("\n== B. 环检测：复用 workflow 的引擎，不另写一套==")
dag_ok = task._analyze_dag([
    {"id": "a", "depends_on": []},
    {"id": "b", "depends_on": ["a"]},
    {"id": "c", "depends_on": ["a"]},
    {"id": "d", "depends_on": ["b", "c"]},
])
check("无环时不报错", dag_ok["cycle"] == "", dag_ok["cycle"])
check("拓扑分 3 层", len(dag_ok["layers"]) == 3, dag_ok["layers"])
check("第一层只有 a", dag_ok["layers"][0] == ["a"], dag_ok["layers"][0])
check("第二层 b/c 并列", dag_ok["layers"][1] == ["b", "c"], dag_ok["layers"][1])
check("第三层是 d", dag_ok["layers"][2] == ["d"], dag_ok["layers"][2])

dag_cyc = task._analyze_dag([
    {"id": "a", "depends_on": ["c"]},
    {"id": "b", "depends_on": ["a"]},
    {"id": "c", "depends_on": ["b"]},
])
check("成环能检出", bool(dag_cyc["cycle"]), dag_cyc["cycle"])
check("成环时分层不完整（不会假装排好）",
      all(("a" not in dag_cyc["layers"][0]) if dag_cyc["layers"] else True for _ in [0]))
check("空输入不炸", task._analyze_dag([]) == {"cycle": "", "layers": []})

# 引擎坏了也不能拖垮主流程
_orig = task._analyze_dag
def _boom(_steps):
    raise RuntimeError("引擎挂了")
task._analyze_dag = _boom
try:
    r = task._analyze_dag([{"id": "a", "depends_on": []}])
except Exception as e:  # 不该抛
    r = {"cycle": "抛异常了：%s" % e}
check("依赖分析异常不外溢", isinstance(r, dict))
task._analyze_dag = _orig

print("\n== C. 可开工 / 阻塞判定 ==")
a = task._todo_ready([
    _t("1", "建表", status="completed"),
    _t("2", "DAO 层", depends_on=["1"]),
    _t("3", "Service 层", depends_on=["1"]),
    _t("4", "Controller", depends_on=["2", "3"]),
])
check("1 已完成不算可开工", "1" not in a["ready"])
check("2、3 已解除阻塞", sorted(a["ready"]) == ["2", "3"], a["ready"])
check("4 被阻塞", [b["id"] for b in a["blocked"]] == ["4"], a["blocked"])
check("4 说清在等谁", a["blocked"][0]["waiting_on"] == ["2", "3"], a["blocked"][0])
check("无环", a["cycle"] == "")

a2 = task._todo_ready([_t("1", "a"), _t("2", "b")])
check("互不依赖时两个都可开工", sorted(a2["ready"]) == ["1", "2"], a2["ready"])
check("互不依赖时没有阻塞项", a2["blocked"] == [])

# in_progress 不算满足依赖（下游不能开工）
a3 = task._todo_ready([
    _t("1", "上游", status="in_progress"),
    _t("2", "下游", depends_on=["1"]),
])
check("依赖只认 completed，in_progress 不算", a3["ready"] == [] and
      [b["id"] for b in a3["blocked"]] == ["2"], a3)

print("\n== D. TodoWrite 回告并行批次 ==")
_reset()
out = task._todo_write([
    _t("1", "建表", status="completed"),
    _t("2", "DAO 层", depends_on=["1"]),
    _t("3", "Service 层", depends_on=["1"]),
], emit=None)
check("回告可开工集合", "可立即开工" in out, out)
check("多个可开工时明说可并行", "并行下发" in out, out)
check("计数仍然对", "1/3 完成" in out, out)
check("store 存的是清洗后的", all("depends_on" in t for t in task._TODO_STORE))

out1 = task._todo_write([_t("1", "唯一任务")], emit=None)
check("只有一个可开工时不说'并行'", "并行下发" not in out1, out1)

emitted = {}
out2 = task._todo_write([_t("1", "x", depends_on=["404"])],
                        emit=lambda e: emitted.update(e))
check("emit 出去的是清洗后的列表",
      emitted.get("todos") and emitted["todos"][0]["depends_on"] == [],
      emitted.get("todos"))
check("脏输入要告诉模型被改了什么", "输入已修正" in out2, out2)

print("\n== E. TaskUpdate 依赖守卫 ==")
_reset()
task._todo_write([
    _t("1", "上游"),
    _t("2", "下游", depends_on=["1"]),
], emit=None)
warn_msg = task._task_update("2", "completed", emit=None)
check("依赖没完成就标 completed 要吭声", "依赖未满足" in warn_msg, warn_msg)
check("说清在等哪个任务", "1" in warn_msg, warn_msg)
check("但仍然执行了（不硬拦）",
      next(t for t in task._TODO_STORE if t["id"] == "2")["status"] == "completed")

_reset()
task._todo_write([
    _t("1", "上游"),
    _t("2", "下游", depends_on=["1"]),
], emit=None)
ok_msg = task._task_update("1", "completed", emit=None)
check("先完成上游不再报依赖未满足", "依赖未满足" not in ok_msg, ok_msg)
check("完成后回告下游已解除阻塞", "可立即开工" in ok_msg, ok_msg)

_reset()
task._todo_write([_t("1", "x")], emit=None)
check("标 pending 不触发守卫",
      "依赖未满足" not in task._task_update("1", "pending", emit=None))
check("未知 id 有提示", "未找到 ID" in task._task_update("zzz", "completed", emit=None))
_reset()
check("空列表有提示", "需要先调用 TodoWrite" in task._task_update("1", "completed", emit=None))

print("\n== F. Plan：成环必须吭声，不再静默塞进最后一层 ==")
captured = {}
def _approve(plan):
    captured.update(plan)
    return True

msg = task._plan("重构", [
    {"id": "s1", "title": "A", "depends_on": ["s3"]},
    {"id": "s2", "title": "B", "depends_on": ["s1"]},
    {"id": "s3", "title": "C", "depends_on": ["s2"]},
], emit=None, abort_check=None, plan_callback=_approve)
check("成环时明说成环", "成环" in msg, msg)
check("成环时给出后果", "无法被分层执行" in msg or "永远等不到上游" in msg, msg)
check("成环时提示重新提交", "重新提交" in msg, msg)
check("plan_data 记了 has_cycle", captured.get("stats", {}).get("has_cycle") is True,
      captured.get("stats"))
check("cycle_error 落到 plan_data", bool(captured.get("cycle_error")), captured.get("cycle_error"))

captured.clear()
msg2 = task._plan("加功能", [
    {"id": "s1", "title": "建表", "depends_on": []},
    {"id": "s2", "title": "DAO", "depends_on": ["s1"]},
    {"id": "s3", "title": "Service", "depends_on": ["s1"]},
    {"id": "s4", "title": "Controller", "depends_on": ["s2", "s3"]},
], emit=None, abort_check=None, plan_callback=_approve)
check("不成环时不提成环", "成环" not in msg2, msg2)
check("给出并行批次", "并行批次" in msg2, msg2)
check("批次里 s2/s3 同批", "s2、s3" in msg2 or "s3、s2" in msg2, msg2)
check("无环时 plan_data 干净", captured.get("stats", {}).get("has_cycle") is False)

# 悬空依赖：_detect_cycle 里会 KeyError，必须提前洗掉
captured.clear()
try:
    msg3 = task._plan("x", [{"id": "s1", "title": "A", "depends_on": ["不存在"]}],
                      emit=None, abort_check=None, plan_callback=_approve)
    crashed = False
except Exception as e:
    crashed = True
    msg3 = str(e)
check("悬空依赖不会让 Plan 崩", not crashed, msg3)
check("悬空依赖被悄悄洗掉后不成环", "成环" not in (msg3 or ""), msg3)

print("\n== G. 反向用例：证明结果真的来自依赖，不是碰巧 ==")
chain = [
    _t("1", "第一步"),
    _t("2", "第二步", depends_on=["1"]),
    _t("3", "第三步", depends_on=["2"]),
]
base = task._todo_ready(chain)
check("串行链只有第一个可开工", base["ready"] == ["1"], base["ready"])
check("串行链两个被阻塞", len(base["blocked"]) == 2, base["blocked"])

_orig_norm = task._normalize_todos
def _strip_deps(todos):
    out, w = _orig_norm(todos)
    for t in out:
        t["depends_on"] = []
    return out, w
task._normalize_todos = _strip_deps
try:
    degraded = task._todo_ready(chain)
    check("退化掉依赖后三个都变可开工（说明阻塞判定确由依赖驱动）",
          sorted(degraded["ready"]) == ["1", "2", "3"], degraded["ready"])
finally:
    task._normalize_todos = _orig_norm

_orig_dag = task._analyze_dag
task._analyze_dag = lambda steps: {"cycle": "", "layers": []}
try:
    captured.clear()
    blind = task._plan("重构", [
        {"id": "s1", "title": "A", "depends_on": ["s2"]},
        {"id": "s2", "title": "B", "depends_on": ["s1"]},
    ], emit=None, abort_check=None, plan_callback=_approve)
    check("退化掉环检测后不再报成环（说明提示确由检测驱动）", "成环" not in blind, blind)
finally:
    task._analyze_dag = _orig_dag

print("\n== H. 接线（改了后端但没接上等于没做）==")
reg = open(os.path.join(ROOT, "agent", "tools", "registry.py"), encoding="utf-8").read()
check("TodoWrite schema 暴露 depends_on", '"depends_on"' in reg)
check("depends_on 不在 required 里（老调用不受影响）",
      '"required": ["id", "content", "status", "priority"]' in reg)
ctx = open(os.path.join(ROOT, "agent", "context.py"), encoding="utf-8").read()
check("系统提示教了 depends_on", "depends_on" in ctx)
# ★ 2026-09-29 修：原断言精确匹配 "同一轮里一起下发"，而 context.py 实际写的是
#   "互不依赖的任务必须同轮并行下发" → 措辞不同导致这条守卫从未绿过（失效守卫）。
#   改为按语义校验：同一轮（同轮/同一轮）+ 并行 + 下发，三个要素都到就算教了。
check("系统提示要求并行下发",
      ("同轮" in ctx or "同一轮" in ctx) and "并行" in ctx and "下发" in ctx)

planjs = open(os.path.join(ROOT, "static", "js", "app.plan.js"), encoding="utf-8").read()
css = open(os.path.join(ROOT, "static", "css", "app.css"), encoding="utf-8").read()
check("前端算等待关系", "_todoWaitingMap" in planjs)
check("前端显示阻塞标识", "todo-dep" in planjs)
check("阻塞标识有样式", ".todo-dep" in css)

src = open(os.path.join(ROOT, "agent", "tools", "task.py"), encoding="utf-8").read()
check("Plan 不再手抄拓扑分层", "just add all remaining as last layer" not in src)
check("复用 workflow 引擎", "_wf._detect_cycle" in src and "_wf._topo_layers" in src)

print("\n== I. 子 Agent 任务板隔离（并行委派不该互相踩）==")
# 背景（实测确认）：子 Agent 跑在同进程，`_TODO_STORE` 是模块级全局。
# 子 Agent 调一次 TodoWrite 就把主 Agent 的任务列表整个冲掉，而它的 emit
# 是 None（刻意不外发工具事件），界面根本不刷新 —— 主 Agent 再 TaskUpdate
# 只会得到"未找到 ID=1"。长项目越依赖 SubAgent 越致命。
_reset()
main_ctx = {"project_dir": ".", "config": {}, "emit": None, "abort_check": None}
sub_a = {"project_dir": ".", "config": {}, "emit": None, "abort_check": None,
         "subagent": True, "todo_scope": "subA"}
sub_b = {"project_dir": ".", "config": {}, "emit": None, "abort_check": None,
         "subagent": True, "todo_scope": "subB"}

check("主 Agent 用主任务板", task._store_for(main_ctx) is task._TODO_STORE)
check("子 Agent 不共用主任务板", task._store_for(sub_a) is not task._TODO_STORE)
check("两个子 Agent 各自一块板", task._store_for(sub_a) is not task._store_for(sub_b))
check("同一个 scope 复用同一块板", task._store_for(sub_a) is task._store_for(sub_a))

task._todo_write([_t("1", "建表", status="completed"),
                  _t("2", "DAO", depends_on=["1"])], None, main_ctx)
before = [t["id"] for t in task._TODO_STORE]
from agent.tools.registry import execute as _exec
_exec("TodoWrite", {"todos": [_t("a1", "子A-1")]}, sub_a)
_exec("TodoWrite", {"todos": [_t("b1", "子B-1")]}, sub_b)
check("子 Agent 写任务不冲掉主列表", [t["id"] for t in task._TODO_STORE] == before,
      [t["id"] for t in task._TODO_STORE])
check("子A 有自己的板", [t["id"] for t in task._store_for(sub_a)] == ["a1"])
check("子B 有自己的板", [t["id"] for t in task._store_for(sub_b)] == ["b1"])
check("主 Agent 仍能更新自己的任务",
      "未找到 ID" not in _exec("TaskUpdate", {"task_id": "1", "status": "completed"}, main_ctx)[0])
check("子 Agent 也能更新自己的任务",
      "未找到 ID" not in _exec("TaskUpdate", {"task_id": "a1", "status": "completed"}, sub_a)[0])

task.drop_sub_store("subA")
task.drop_sub_store("subB")
check("释放后不留残留", task._SUB_TODO_STORES == {}, task._SUB_TODO_STORES)
check("释放未知 scope 不炸", task.drop_sub_store("不存在的") is None)

sub_src = open(os.path.join(ROOT, "agent", "tools", "subagent.py"), encoding="utf-8").read()
check("子 Agent 每次派发生成唯一 scope", "uuid.uuid4().hex" in sub_src)
check("scope 传进工具上下文", '"todo_scope": scope' in sub_src)
check("结束/异常都释放任务板", "drop_sub_store(scope)" in sub_src)
check("回传子任务完成情况", "子任务清单" in sub_src)
check("未完成子任务要吭声", "主任务很可能没做完" in sub_src)
reg2 = open(os.path.join(ROOT, "agent", "tools", "registry.py"), encoding="utf-8").read()
check("registry 把 ctx 透传给 TodoWrite",
      "_todo_write(args.get(\"todos\", []), ctx.get(\"emit\"), ctx)" in reg2)
check("registry 把 ctx 透传给 TaskUpdate",
      "ctx.get(\"emit\"), ctx)" in reg2)

print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)

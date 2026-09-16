# -*- coding: utf-8 -*-
"""工作流引擎测试：全部用 fake providers.chat，不打真实 LLM、不起线程外依赖。"""
import json
import os
import re
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import workflow as wfmod
from agent import providers as prov
from agent import context as ctxmod

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  FAIL  " + name + ("  -> " + str(extra) if extra else ""))


tmp = tempfile.mkdtemp()

# ── fake 环境：build_system_prompt / providers.chat ──
ctxmod.build_system_prompt = lambda project_dir, config: "SYS-FAKE"

CALLS = []  # 记录每次 chat 收到的 user prompt


def _make_fake_chat(fail_keywords=()):
    def fake_chat(prov_cfg, messages, tools=None, max_tokens=2000, temperature=0.7):
        user = messages[-1]["content"] if messages else ""
        CALLS.append(user)
        if any(k in user for k in fail_keywords):
            raise RuntimeError("boom")
        yield {"type": "text", "text": "OUT[" + user[-24:] + "]"}
        yield {"type": "done", "reason": "stop"}
    return fake_chat


def run_ok_flow(project_dir, steps, variables=None):
    """跑一个全成功的工作流，返回 run。"""
    prov.chat = _make_fake_chat()
    w = {"id": "wf_test", "name": "t", "steps": steps}
    return wfmod.run_workflow(project_dir, w, {}, variables=variables or {},
                              readonly_tools={"Read", "Grep"}, allow_write=False)


print("== 1. normalize / validate ==")
n = wfmod.normalize_workflow({"name": "x", "steps": [
    {"id": "s 1.dot", "prompt": "a"}, {"id": "s 1.dot", "prompt": "b"},
    {"id": "s2", "prompt": "c", "mode": "离谱", "tools": "everything"},
]})
check("id 清洗 + 去重", n["steps"][0]["id"] != n["steps"][1]["id"]
      and "." not in n["steps"][0]["id"] and " " not in n["steps"][0]["id"],
      [s["id"] for s in n["steps"]])
check("非法 mode/tools 回退默认", n["steps"][2]["mode"] == "standard"
      and n["steps"][2]["tools"] == "all")
check("stop_on_error 默认 True", n["steps"][0]["stop_on_error"] is True)

check("空步骤 → 报错", wfmod.validate_workflow({"steps": []}) != "")
check("依赖不存在 → 报错", wfmod.validate_workflow({"steps": [
    {"id": "s1", "depends_on": ["ghost"]}]}) != "")
check("合法 DAG 通过", wfmod.validate_workflow({"steps": [
    {"id": "s1", "depends_on": []}, {"id": "s2", "depends_on": ["s1"]}]}) == "")
check("环检测拦截", wfmod.validate_workflow({"steps": [
    {"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]}]}).find("循环依赖") >= 0)

print("== 2. 模板插值 ==")
states = {"s1": {"status": "ok", "output": "改了 3 个文件"}}
check("引用上游输出", wfmod.interpolate(
    "上一步结果：{{s1.output}}", {}, states) == "上一步结果：改了 3 个文件")
check("引用 input 字典", wfmod.interpolate(
    "任务：{{input}}", {"input": "写测试", "note": ""}, {}) == "任务：input: 写测试",
    wfmod.interpolate("任务：{{input}}", {"input": "写测试", "note": ""}, {}))
check("未知引用替换为空", wfmod.interpolate(
    "x={{ghost.output}}", {}, states) == "x=")
check("ok 布尔化", wfmod.interpolate("{{s1.ok}}", {}, states) == "true")

print("== 3. when 条件 ==")
ev = lambda e: wfmod.eval_condition(e, {}, states)
check("空条件恒真", ev("") is True)
check("== false", ev("{{s1.ok}} == false") is False)
check("== true", ev("{{s1.ok}} == true") is True)
check("contains", ev("{{s1.output}} contains 3 个") is True)
check("not_contains", ev("{{s1.output}} not_contains 999") is True)
check("is_empty", ev("{{ghost.output}} is_empty") is True)
check("裸变量非空即真", ev("{{s1.output}}") is True)
check("解析不了的条件不拦截", ev("###乱写###") is True)

print("== 4. 存取回路 ==")
w = wfmod.normalize_workflow({"name": "存取测试", "steps": [
    {"id": "s1", "prompt": "a"}, {"id": "s2", "prompt": "b", "depends_on": ["s1"]}]})
saved, err = wfmod.upsert_workflow(tmp, w)
check("upsert 保存成功", saved and not err, err)
check("load 读回一致", wfmod.load_workflows(tmp)[0]["name"] == "存取测试")
w["description"] = "更新过"
saved2, _ = wfmod.upsert_workflow(tmp, w)
flows = wfmod.load_workflows(tmp)
check("同 id 更新不重复插入", saved2 and len(flows) == 1 and flows[0]["description"] == "更新过")
bad = wfmod.normalize_workflow({"name": "bad", "steps": [
    {"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]}]})
ok3, err3 = wfmod.upsert_workflow(tmp, bad)
check("环依赖拒绝入库", not ok3 and "循环依赖" in err3, err3)

print("== 5. 线性流水线端到端（fake LLM） ==")
CALLS.clear()
run = run_ok_flow(tmp, [
    {"id": "s1", "prompt": "第一步：{{input}}"},
    {"id": "s2", "prompt": "第二步收到：{{s1.output}}", "depends_on": ["s1"]},
    {"id": "s3", "prompt": "第三步收到：{{s2.output}}", "depends_on": ["s2"]},
], variables={"input": "给 utils.js 补测试"})
check("运行完成", run["status"] == "done", run.get("error"))
check("三步全部 ok", all(run["steps"][s]["status"] == "ok" for s in ("s1", "s2", "s3")))
check("上游输出传到下游", "OUT[" in run["steps"]["s2"]["input"]
      and "OUT[" in run["steps"]["s2"]["output"],
      run["steps"]["s2"]["input"])
check("运行记录落盘可回放", wfmod.load_run(tmp, run["run_id"])["status"] == "done")
saved = wfmod.load_run(tmp, run["run_id"])
check("运行记录内嵌步骤结构快照", isinstance(saved.get("workflow_steps"), list)
      and [s["id"] for s in saved["workflow_steps"]] == ["s1", "s2", "s3"],
      saved.get("workflow_steps"))
check("快照含渲染所需字段", all(("prompt" in s and "name" in s) for s in saved["workflow_steps"]))
check("最近运行列表", any(r["run_id"] == run["run_id"] for r in wfmod.list_runs(tmp)))

print("== 6. 失败即停 + 级联跳过 ==")
prov.chat = _make_fake_chat(fail_keywords=("必炸",))
run = wfmod.run_workflow(tmp, {"id": "wf_f", "name": "f", "steps": [
    {"id": "s1", "prompt": "正常步骤"},
    {"id": "s2", "prompt": "必炸步骤", "depends_on": ["s1"]},
    {"id": "s3", "prompt": "依赖炸掉的一步", "depends_on": ["s2"]},
]}, {}, variables={})
check("运行状态 failed", run["status"] == "failed")
check("失败步记录错误", run["steps"]["s2"]["status"] == "failed"
      and "boom" in run["steps"]["s2"]["error"])
check("下游被跳过", run["steps"]["s3"]["status"] == "skipped")
check("错误信息可读", "stop_on_error" in run.get("error", ""))

print("== 7. when 跳过 ==")
prov.chat = _make_fake_chat()
run = wfmod.run_workflow(tmp, {"id": "wf_w", "name": "w", "steps": [
    {"id": "s1", "prompt": "正常"},
    {"id": "s2", "prompt": "不该跑", "depends_on": ["s1"], "when": "{{s1.ok}} == false"},
]}, {}, variables={})
check("when 不满足 → skipped", run["steps"]["s2"]["status"] == "skipped"
      and "when" in run["steps"]["s2"]["output"])
check("when 跳过不算失败", run["status"] == "done")

print("== 8. 并行执行 ==")
import time as _t
prov.chat = _make_fake_chat()


def slow_chat(prov_cfg, messages, tools=None, max_tokens=2000, temperature=0.7):
    _t.sleep(0.6)
    yield {"type": "text", "text": "PARALLEL-OUT"}
    yield {"type": "done", "reason": "stop"}


prov.chat = slow_chat
t0 = _t.time()
run = wfmod.run_workflow(tmp, {"id": "wf_p", "name": "p", "steps": [
    {"id": "a", "prompt": "并行A"}, {"id": "b", "prompt": "并行B"},
    {"id": "c", "prompt": "汇聚", "depends_on": ["a", "b"]},
]}, {}, variables={})
elapsed = _t.time() - t0
check("并行分支全部 ok", all(run["steps"][s]["status"] == "ok" for s in ("a", "b", "c")))
check("两个无依赖步骤并行（串行要 1.8s，并行约 1.2s）", elapsed < 1.65, "%.2fs" % elapsed)

print("== 9. 手动中止 ==")
prov.chat = _make_fake_chat()
rid = wfmod.new_run_id()
wfmod.abort_run(rid)  # 提前设 abort 信号
run = wfmod.run_workflow(tmp, {"id": "wf_ab", "name": "ab", "steps": [
    {"id": "s1", "prompt": "x"}]}, {}, variables={}, run_id=rid)
check("中止后状态 failed", run["status"] == "failed")
check("步骤标记 skipped", run["steps"]["s1"]["status"] == "skipped")

print("== 10. 默认布局 ==")
pos = wfmod.default_layout([{"id": "s1", "depends_on": []},
                            {"id": "s2", "depends_on": ["s1"]}])
check("布局按层排布", pos["s2"]["x"] > pos["s1"]["x"], pos)

print("== 11. 前端「查看」必须真正打开弹窗（防回归：曾漏 openModal 导致点击无反应） ==")
try:
    import io as _io
    _panels = _io.open(os.path.join(ROOT, "static", "js", "panels.js"),
                       encoding="utf-8").read()
    _m = re.search(r"function openWfRunById\(rid\) \{.*?\n  \}", _panels, re.S)
    check("panels.js 能找到 openWfRunById", bool(_m))
    if _m:
        body = _m.group(0)
        check("openWfRunById 调用 openModal('wfRunModal')",
              "openModal('wfRunModal')" in body)
        check("openWfRunById 有防连点守卫", "wfOpening" in body)
        check("openWfRunById 优先用 workflow_steps 快照",
              "run.workflow_steps" in body)
    _poll = re.search(r"function startWfPoll\(\) \{.*?\n  \}", _panels, re.S)
    if _poll:
        check("轮询有失败自停（failCount）", "failCount" in _poll.group(0))
    else:
        check("panels.js 能找到 startWfPoll", False)
except OSError as e:
    check("panels.js 可读", False, str(e))

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

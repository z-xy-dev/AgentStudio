# -*- coding: utf-8 -*-
"""
工作流引擎（Workflow Engine）
-----------------------------
把"多步 agent 任务"固化成可复用、可一键运行的流水线：

  工作流 = 步骤 DAG。每个步骤 = 提示词模板 + 模型 + 工具权限 + 依赖。
  步骤间用 {{s<id>.output}} 引用上游输出，用 when 条件控制是否跳过。

设计底线（与 SubAgent / Automations 保持同构，不另起炉灶）：
  1. 每个步骤就是一个 mini agent loop（复用 _subagent 的成熟模式），
     绝不为工作流单独发明一套循环；
  2. 并行调度 = 拓扑就绪的步骤同时跑（线程池，最多 4 个），与主循环
     execute_tools_parallel 的并发纪律一致；
  3. 每次运行的每步输入/输出都落盘（.agentstudio/workflow_runs/），
     界面可回放"第 N 步为什么失败"——可解释性是功能需求。

数据模型（.agentstudio/workflows.json）：
  {"workflows": [{
      "id": "wf_xxxxxxxx", "name": "...", "description": "",
      "steps": [{
          "id": "s1", "name": "实现功能",
          "prompt": "请实现 {{input}}，完成后运行测试",
          "mode": "standard",            # fast(5轮)/standard(12轮)/deep(25轮)
          "tools": "all",                # all / read / none
          "model_id": "",                # 空=用当前激活模型
          "depends_on": [],              # 上游步骤 id
          "when": "",                    # 条件，如 "{{s0.ok}} == false"（空=总是执行）
          "stop_on_error": true,         # 本步失败时是否终止整个工作流
          "layout": {"x": 40, "y": 40}   # 画布坐标（仅 UI 用）
      }]
  }]}

运行记录（.agentstudio/workflow_runs/run_<run_id>.json）：
  {"run_id": "...", "workflow_id": "...", "status": "running|done|failed",
   "variables": {...}, "steps": {"s1": {"status": "ok|failed|skipped|running|pending",
   "input": "...", "output": "...", "turns": 3, "error": ""}}}
"""
import copy
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

WORKFLOWS_FILE = os.path.join(".agentstudio", "workflows.json")
RUNS_DIR = os.path.join(".agentstudio", "workflow_runs")

MODE_CONFIGS = {          # 与 SubAgent 的三档语义完全一致
    "fast": {"max_turns": 5, "temperature": 0.3, "label": "快速"},
    "standard": {"max_turns": 12, "temperature": 0.7, "label": "标准"},
    "deep": {"max_turns": 25, "temperature": 0.7, "label": "深度"},
}
PARALLEL_MAX_WORKERS = 4  # 与主循环 execute_tools_parallel 的并发纪律一致
RUN_TIMEOUT_SECONDS = 3600  # 单次工作流总时长护栏


# ────────────────────────── 存取 ──────────────────────────

def workflows_path(project_dir):
    return os.path.join(project_dir, WORKFLOWS_FILE)


def load_workflows(project_dir):
    path = workflows_path(project_dir)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("workflows", []) or []
    except Exception:
        return []


def save_workflows(project_dir, workflows):
    d = os.path.join(project_dir, ".agentstudio")
    os.makedirs(d, exist_ok=True)
    try:
        with open(workflows_path(project_dir), "w", encoding="utf-8") as f:
            json.dump({"workflows": workflows}, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def upsert_workflow(project_dir, wf):
    """按 id 插入或更新。返回 (ok, error)。保存前做结构校验（含环检测）。"""
    wf = normalize_workflow(wf)
    err = validate_workflow(wf)
    if err:
        return False, err
    flows = load_workflows(project_dir)
    for i, old in enumerate(flows):
        if old.get("id") == wf["id"]:
            flows[i] = wf
            break
    else:
        flows.append(wf)
    return save_workflows(project_dir, flows), ""


def delete_workflow(project_dir, wf_id):
    flows = [w for w in load_workflows(project_dir) if w.get("id") != wf_id]
    return save_workflows(project_dir, flows)


def normalize_workflow(wf):
    wf = dict(wf or {})
    if not wf.get("id"):
        wf["id"] = "wf_" + uuid.uuid4().hex[:8]
    wf["name"] = str(wf.get("name") or "").strip() or "未命名工作流"
    wf["description"] = str(wf.get("description") or "")
    steps = []
    seen_ids = set()
    for s in wf.get("steps") or []:
        s = dict(s or {})
        sid = str(s.get("id") or "").strip() or ("s" + uuid.uuid4().hex[:6])
        # id 会进模板引用（{{s1.output}}），拦掉分隔符和空白
        sid = re.sub(r"[{}\.\s]", "_", sid) or ("s" + uuid.uuid4().hex[:6])
        while sid in seen_ids:
            sid = sid + "_" + uuid.uuid4().hex[:4]
        seen_ids.add(sid)
        s["id"] = sid
        s["name"] = str(s.get("name") or "").strip() or sid
        s["prompt"] = str(s.get("prompt") or "")
        s["mode"] = s.get("mode") if s.get("mode") in MODE_CONFIGS else "standard"
        s["tools"] = s.get("tools") if s.get("tools") in ("all", "read", "none") else "all"
        s["model_id"] = str(s.get("model_id") or "")
        s["depends_on"] = [str(d) for d in (s.get("depends_on") or []) if d]
        s["when"] = str(s.get("when") or "").strip()
        s["stop_on_error"] = bool(s.get("stop_on_error", True))
        if isinstance(s.get("layout"), dict):
            s["layout"] = {"x": s["layout"].get("x", 0), "y": s["layout"].get("y", 0)}
        else:
            s["layout"] = None
        steps.append(s)
    wf["steps"] = steps
    return wf


def validate_workflow(wf):
    """返回错误说明；合法返回空串。重点拦 DAG 成环。"""
    steps = wf.get("steps") or []
    if not steps:
        return "工作流至少需要一个步骤"
    ids = {s["id"] for s in steps}
    for s in steps:
        for d in s.get("depends_on") or []:
            if d not in ids:
                return "步骤「%s」依赖了不存在的步骤 %s" % (s.get("name") or s.get("id"), d)
    return _detect_cycle(steps)


def _detect_cycle(steps):
    """Kahn 拓扑排序：排不尽 = 有环。"""
    indeg = {s["id"]: len(set(s["depends_on"])) for s in steps}
    children = {s["id"]: [] for s in steps}
    for s in steps:
        for d in set(s["depends_on"]):
            children[d].append(s["id"])
    queue = [i for i, n in indeg.items() if n == 0]
    seen = 0
    while queue:
        n = queue.pop()
        seen += 1
        for m in children[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                queue.append(m)
    if seen != len(steps):
        cyc = [str(s.get("name") or s.get("id")) for s in steps if indeg[s["id"]] > 0]
        return "步骤存在循环依赖：%s" % "、".join(cyc)
    return ""


def _topo_layers(steps):
    """按依赖分层（画布默认布局用）。返回 [[step_id, ...], ...]"""
    if not steps:
        return []
    indeg = {s["id"]: len(set(s["depends_on"])) for s in steps}
    children = {s["id"]: [] for s in steps}
    for s in steps:
        for d in set(s["depends_on"]):
            children[d].append(s["id"])
    layers, cur = [], [i for i, n in indeg.items() if n == 0]
    while cur:
        layers.append(sorted(cur))
        nxt = []
        for sid in cur:
            for c in children[sid]:
                indeg[c] -= 1
                if indeg[c] == 0:
                    nxt.append(c)
        cur = nxt
    return layers


def default_layout(steps):
    """画布默认坐标：按拓扑深度从左到右排布。返回 {sid: {"x":..,"y":..}}"""
    pos = {}
    for depth, layer in enumerate(_topo_layers(steps)):
        for row, sid in enumerate(layer):
            pos[sid] = {"x": 40 + depth * 250, "y": 30 + row * 130}
    return pos


# ────────────────────── 模板与条件 ──────────────────────

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_\-]+(?:\.[a-zA-Z0-9_\-]+)?)\s*\}\}")


def _resolve_var(ref, variables, step_states):
    """解析变量引用：input / s<id>.output / s<id>.status / s<id>.ok。"""
    if ref == "input":
        if isinstance(variables, dict):
            return "\n".join("%s: %s" % (k, v) for k, v in variables.items() if v)
        return str(variables or "")
    parts = ref.split(".", 1)
    if len(parts) == 2:
        sid, field = parts[0], parts[1].strip()
        st = step_states.get(sid)
        if st is None:
            return ""
        if field == "output":
            return st.get("output") or ""
        if field == "status":
            return st.get("status") or ""
        if field == "ok":
            return "true" if st.get("status") == "ok" else "false"
    return ""


def interpolate(template, variables, step_states):
    """把提示词模板里的 {{ref}} 替换成实际值；未知引用替换为空串。"""
    return _VAR_RE.sub(
        lambda m: _resolve_var(m.group(1), variables, step_states), template or "")


_COND_RE = re.compile(
    r"^\s*(\{\{[^}]+\}\}|\S+)\s*(==|!=|contains|not_contains|is_empty|not_empty)\s*(\{\{[^}]+\}\}|\"\S*\"|'\S*'|\S+)?\s*$"
)


def eval_condition(expr, variables, step_states):
    """when 条件求值。支持单条比较：
       A == B / A != B / A contains B / A not_contains B / A is_empty / A not_empty
       空表达式 = 恒真；解析不了的条件不拦截执行（宁多跑不误停）。"""
    expr = (expr or "").strip()
    if not expr:
        return True

    def _atom(tok):
        if not tok:
            return ""
        if tok.startswith("{{") and tok.endswith("}}"):
            return _resolve_var(tok[2:-2].strip(), variables, step_states)
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
            return tok[1:-1]
        return tok

    # 纯变量引用：非空且非 "false" 即真
    m = _VAR_RE.fullmatch(expr)
    if m:
        v = _resolve_var(m.group(1), variables, step_states)
        return bool(v) and v != "false"

    m = _COND_RE.match(expr)
    if not m:
        return True
    a_raw, op, b_raw = m.group(1), m.group(2), m.group(3) or ""
    a = _atom(a_raw)
    b = _atom(b_raw)

    if op == "==":
        return a.strip() == b.strip()
    if op == "!=":
        return a.strip() != b.strip()
    if op == "contains":
        return b in a
    if op == "not_contains":
        return b not in a
    if op == "is_empty":
        return not a.strip()
    if op == "not_empty":
        return bool(a.strip())
    return True


# ────────────────────── 运行记录 ──────────────────────

def _runs_dir(project_dir):
    d = os.path.join(project_dir, RUNS_DIR)
    os.makedirs(d, exist_ok=True)
    return d


def _save_run(project_dir, run):
    try:
        path = os.path.join(_runs_dir(project_dir), "run_%s.json" % run["run_id"])
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(run, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        pass


def list_runs(project_dir, limit=20):
    d = _runs_dir(project_dir)
    runs = []
    try:
        files = sorted((f for f in os.listdir(d)
                        if f.startswith("run_") and f.endswith(".json")), reverse=True)[:limit]
        for fn in files:
            r = load_run(project_dir, fn[4:-5])
            if r:
                runs.append(r)
    except Exception:
        pass
    return runs


def load_run(project_dir, run_id):
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", run_id or ""):
        return None
    path = os.path.join(_runs_dir(project_dir), "run_%s.json" % run_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# ────────────────────── 执行 ──────────────────────

# 进行中的运行：run_id -> threading.Event（abort 信号）
_ACTIVE_RUNS = {}
_ACTIVE_LOCK = threading.Lock()


def new_run_id():
    return ("wfr_" + datetime.now().strftime("%Y%m%d_%H%M%S")
            + "_" + uuid.uuid4().hex[:5])


def abort_run(run_id):
    """设置中止信号。运行尚未注册时先占位——否则"刚点运行就点中止"
    的 abort 会因为线程还没来得及注册而丢失。"""
    with _ACTIVE_LOCK:
        ev = _ACTIVE_RUNS.get(run_id)
        if ev is None:
            ev = threading.Event()
            _ACTIVE_RUNS[run_id] = ev
        ev.set()
        return True


def _abort_requested(run_id):
    with _ACTIVE_LOCK:
        ev = _ACTIVE_RUNS.get(run_id)
    return bool(ev and ev.is_set())


def run_workflow(project_dir, wf, config, variables=None,
                 readonly_tools=None, allow_write=False,
                 model_override_fn=None, run_id=None):
    """运行一个工作流（阻塞直到完成）。返回运行记录 dict。

    - config: 全局配置（server.py 的 config）
    - readonly_tools: 只读工具名集合（未开 allow_write 时步骤只能用这些）
    - model_override_fn(model_id) -> runtime_config：由 server.py 注入，
      负责 _MAIN_CFG_KEYS 裁剪与 fallback 链（避免本模块反向依赖 server）
    """
    run_id = run_id or new_run_id()
    variables = variables if isinstance(variables, dict) else (
        {"input": str(variables)} if variables else {})
    readonly_tools = set(readonly_tools or [])

    wf = normalize_workflow(wf)
    steps = {s["id"]: s for s in wf["steps"]}
    run = {
        "run_id": run_id,
        "workflow_id": wf["id"],
        "workflow_name": wf["name"],
        # 步骤结构快照：回放不再二次查询，且工作流被删除后运行记录仍可完整渲染
        "workflow_steps": wf["steps"],
        "status": "running",
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "finished_at": "",
        "variables": variables,
        "error": "",
        "steps": {sid: {"status": "pending", "output": "", "input": "",
                        "turns": 0, "error": "", "started_at": "", "finished_at": ""}
                  for sid in steps},
    }
    _save_run(project_dir, run)

    # 复用已存在的 abort 事件：run 接口先返回 run_id，前端立刻中止时
    # 信号必须能传到稍后才真正开跑的执行线程
    with _ACTIVE_LOCK:
        ev = _ACTIVE_RUNS.get(run_id)
        if ev is None:
            ev = threading.Event()
            _ACTIVE_RUNS[run_id] = ev
    deadline = time.time() + RUN_TIMEOUT_SECONDS

    def persist():
        _save_run(project_dir, run)

    def _run_step(s):
        """执行单个步骤：mini agent loop（_subagent 同款模式）。"""
        st = run["steps"][s["id"]]
        st["status"] = "running"
        st["started_at"] = datetime.now().isoformat(timespec="seconds")
        prompt = interpolate(s["prompt"], variables, run["steps"])
        st["input"] = prompt
        persist()

        # 模型选择：步骤可指定 model_id，由 server.py 注入的钩子构建运行时配置
        runtime = config
        if s.get("model_id") and callable(model_override_fn):
            try:
                runtime = model_override_fn(s["model_id"]) or config
            except Exception:
                runtime = config

        # 工具权限
        from . import tools as toolmod
        from . import context as _ctx
        from . import providers as _prov
        no_tools_note = ""
        if s["tools"] == "none":
            tool_schemas = []
            no_tools_note = ("\n★ 本步骤【没有任何工具可用】，也不需要：输入里已经给了你所需的全部材料。"
                             "你唯一的交付物是一段纯文本总结/建议；**禁止**输出任何工具调用标记"
                             "（如 <invoke>、DSML 标签）或\"我需要先读取…\"之类的动作宣告。")
        else:
            tool_schemas = toolmod.get_all_tool_schemas(project_dir, runtime)
            if s["tools"] == "read":
                tool_schemas = [t for t in tool_schemas if t.get("category") == "read"]

        sys_prompt = _ctx.build_system_prompt(project_dir, runtime) + (
            "\n\n══════════════════════════════════════════════\n"
            "【工作流步骤模式】\n"
            "══════════════════════════════════════════════\n\n"
            "你正在执行自动化工作流中的一步：%s\n"
            "工作模式：%s（最多 %d 轮）\n\n"
            "★ 执行纪律（必须遵守）：\n"
            "1. 你不带引号的每条文本回复都会被当作**最终交付物**直接交给下游步骤，"
            "没有人在听你说话，不存在\"下一轮继续\"；\n"
            "2. 因此凡是需要了解项目/文件/状态的任务，**必须先实际调用工具取得真实信息**，"
            "在调查完成之前禁止输出任何正式总结——没有工具调用支撑的\"我将开始…\"式回复"
            "等于交付了一张白纸；\n"
            "3. 调查完成后，在最后一条回复里直接给出完整交付物（做了什么 / 结果摘要 / 注意事项）。\n"
            % (s["name"], MODE_CONFIGS[s["mode"]]["label"], MODE_CONFIGS[s["mode"]]["max_turns"])
        ) + no_tools_note

        def allowed(name):
            if s["tools"] == "all":
                return True
            return name in readonly_tools

        messages = [{"role": "system", "content": sys_prompt},
                    {"role": "user", "content": prompt or "请开始。"}]
        prov_cfg = (runtime or {}).get("main") or {}
        mc = MODE_CONFIGS[s["mode"]]
        final_output, turns, error = "", 0, ""

        try:
            while turns < mc["max_turns"]:
                if _abort_requested(run_id):
                    error = "被手动中止"
                    break
                turns += 1
                response_parts, tool_calls = [], []
                # ★ 推理模型：工作流步骤也是多轮循环，同样要累积并回传
                #   reasoning_content（主模型是 DeepSeek-reasoner/GLM-Z1 时，
                #   第 2 轮不回传必 400）；非推理模型由 providers 自动剥离。
                _wf_reasoning_parts = []
                for ev in _prov.chat(prov_cfg, messages, tools=tool_schemas,
                                     max_tokens=2000, temperature=mc["temperature"]):
                    if ev.get("type") == "text":
                        response_parts.append(ev["text"])
                    elif ev.get("type") == "thinking":
                        _wf_reasoning_parts.append(ev["text"])
                    elif ev.get("type") == "tool_calls":
                        # ★ providers.chat 的事件键是 calls（与主循环 loop.py 一致），
                        #   不是 tool_calls——读错键会永远拿到空列表，步骤变成"只说话不干活"
                        tool_calls = ev.get("calls", [])
                assistant_content = "".join(response_parts).strip()

                if tool_calls:
                    tool_results = []
                    for tc in tool_calls:
                        # providers 的 calls 形状: {id, function:{name, arguments:JSON串}}
                        fn = tc.get("function") or {}
                        tc_id = tc.get("id", "") or ("call_" + uuid.uuid4().hex[:8])
                        tc_name = fn.get("name", "")
                        try:
                            tc_args = json.loads(fn.get("arguments") or "{}")
                        except Exception:
                            tc_args = {}
                        if not allowed(tc_name):
                            result = "[Workflow] 本步骤工具权限为「%s」，已拒绝调用 %s" % (
                                s["tools"], tc_name)
                        else:
                            try:
                                result, _ = toolmod.execute(tc_name, tc_args, {
                                    "project_dir": project_dir, "config": runtime,
                                    "emit": None, "abort_check": None,
                                    "tool_id": tc_id, "workflow": True,
                                })
                            except Exception as te:
                                result = "[Workflow] 工具 %s 执行异常: %s" % (tc_name, te)
                        tool_results.append({"role": "tool", "tool_call_id": tc_id,
                                             "content": result})
                    _wf_reasoning = "".join(_wf_reasoning_parts)
                    messages.append({"role": "assistant",
                                     "content": assistant_content or None,
                                     "tool_calls": [
                                         {"id": tc.get("id", "") or "call_" + uuid.uuid4().hex[:8],
                                          "type": "function",
                                          "function": tc.get("function") or {"name": "", "arguments": "{}"}}
                                         for tc in tool_calls],
                                     # 推理模型回传契约；非推理模型发请求时被剥离
                                     **({"reasoning_content": _wf_reasoning} if _wf_reasoning else {})})
                    messages.extend(tool_results)
                else:
                    final_output = assistant_content
                    break
            else:
                if not final_output:
                    error = "已达最大轮数（%d）仍未给出最终结果" % mc["max_turns"]
        except Exception as e:
            error = "%s: %s" % (type(e).__name__, e)

        st["turns"] = turns
        st["finished_at"] = datetime.now().isoformat(timespec="seconds")
        if error:
            st["status"] = "failed"
            st["error"] = error
            st["output"] = final_output
        else:
            st["status"] = "ok"
            st["output"] = final_output or "（本步骤没有文本输出，但已完成 %d 轮）" % turns
        persist()

    def all_done():
        return all(v["status"] not in ("pending", "running")
                   for v in run["steps"].values())

    def failed_with_stop():
        for sid, s in steps.items():
            if run["steps"][sid]["status"] == "failed" and s.get("stop_on_error", True):
                return True
        return False

    def skip_pending(reason=""):
        for sid in steps:
            if run["steps"][sid]["status"] == "pending":
                run["steps"][sid]["status"] = "skipped"
                if reason:
                    run["steps"][sid]["output"] = reason

    try:
        while not all_done():
            if _abort_requested(run_id):
                skip_pending("（工作流被手动中止）")
                run["status"] = "failed"
                run["error"] = "被手动中止"
                break
            if time.time() > deadline:
                skip_pending("（总时长超过 %d 秒护栏）" % RUN_TIMEOUT_SECONDS)
                run["status"] = "failed"
                run["error"] = "总时长超护栏"
                break

            # 级联跳过：上游 failed/skipped → 下游 skipped；when 不满足 → skipped
            changed = True
            while changed:
                changed = False
                for sid, s in steps.items():
                    st = run["steps"][sid]
                    if st["status"] != "pending":
                        continue
                    dep_states = [run["steps"][d]["status"] for d in s["depends_on"]]
                    if any(x in ("failed", "skipped") for x in dep_states):
                        st["status"] = "skipped"
                        st["output"] = "（上游步骤未成功，已跳过）"
                        changed = True
                    elif all(x == "ok" for x in dep_states) and \
                            not eval_condition(s["when"], variables, run["steps"]):
                        st["status"] = "skipped"
                        st["output"] = "（when 条件不满足：%s）" % s["when"]
                        changed = True

            if failed_with_stop():
                skip_pending("（流水线因上游失败而终止）")
                run["status"] = "failed"
                run["error"] = "某步骤失败且 stop_on_error，流水线已终止"
                break
            if all_done():
                break

            ready = [sid for sid, s in steps.items()
                     if run["steps"][sid]["status"] == "pending"
                     and all(run["steps"][d]["status"] == "ok" for d in s["depends_on"])]
            if not ready:
                skip_pending("（无可调度步骤，可能是依赖配置问题）")
                run["status"] = "failed"
                run["error"] = "调度死锁（不应发生，环已在保存时拦截）"
                break

            if len(ready) == 1:
                _run_step(steps[ready[0]])
            else:
                workers = min(PARALLEL_MAX_WORKERS, len(ready))
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = {ex.submit(_run_step, steps[sid]): sid for sid in ready}
                    for fut in as_completed(futs):
                        fut.result()  # _run_step 内部吞异常，这里只是等齐

        if run["status"] == "running":
            run["status"] = "done" if all(
                v["status"] in ("ok", "skipped") for v in run["steps"].values()) else "failed"
    except Exception as e:
        run["status"] = "failed"
        run["error"] = "引擎异常: %s: %s" % (type(e).__name__, e)
    finally:
        run["finished_at"] = datetime.now().isoformat(timespec="seconds")
        persist()
        with _ACTIVE_LOCK:
            _ACTIVE_RUNS.pop(run_id, None)
    return run

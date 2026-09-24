"""agent 主链路（SSE 流式）+ 权限 / 计划 / 中止 / 插话 / 运行态—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

共享状态与核心 helper 在 webapp.state；全局 config 经 S.config 访问，
保持"重新赋值全局可见"的语义（5 处 global config 重赋值点均照此迁移）。
"""
import copy
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

from flask import Blueprint, Response, jsonify, request, send_from_directory

import agent.billing as billing
import agent.harness as harness
import agent.loop as agent_loop
import agent.observability as observability
import agent.providers as providers
import agent.runstate as runstate
import agent.session_state as session_state
import agent.substate as substate
import agent.usage_store as usage_store

from . import state as S
from .state import (
    ABORT, ACTIVE_TURNS, BG_TURNS, BASE_DIR, INJECT, MAX_INJECT_CHARS, NOTIFY_LOCK, NOTIFY_QUEUES,
    PENDING, PLAN_APPROVAL, READONLY_TOOLS, _CONV_ID_RE, _LOCK, _MAIN_CFG_KEYS, _MASK_PREFIX,
    _as_bool, _build_fallback_cfgs, _log, _mask_config, _norm_dir_key,
    _register_turn, _resolve_active_main, _resolve_in_project,
    _safe_project_dir, _safe_seg, _trash, _unmask_config, _unregister_turn,
    conv_path, list_conversations, load_config, load_conversation,
    new_conversation, notify_all, save_config, save_conversation,
)

bp = Blueprint("chat", __name__)

@bp.route("/api/chat/agent", methods=["POST"])
def chat_agent():
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    new_user = {"content": body.get("message", ""), "images": body.get("images") or []}
    cid = body.get("conversation_id") or ""
    if cid and load_conversation(cid):
        conv = load_conversation(cid)
    else:
        conv = new_conversation(project_dir, new_user["content"])
    # 按 turn（而非会话）登记中止标记：多标签打开同一会话互不干扰。
    # turn_id 会随 conv_created 事件下发，前端停止时带回，只停自己这一轮。
    turn_id = uuid.uuid4().hex
    _register_turn(conv["id"], turn_id)
    # 长任务运行态：立刻落盘。这样即使这一轮跑到一半服务没了（崩溃 / 宿主回收
    # 进程），下次启动也能告诉用户"有个任务没跑完、做到哪了"，而不是一片空白。
    runstate.start(conv["id"], turn_id,
                   user_text=str(new_user.get("content") or ""),
                   project_dir=project_dir,
                   model_id=str(S.config.get("active_model_id") or ""))
    history = conv.get("messages", [])
    q = queue.Queue()
    # 让前端尽早拿到会话 id，便于立即停止（新建会话的第一条也能立刻 abort）
    q.put({"type": "conv_created", "conversation_id": conv["id"], "turn_id": turn_id})
    turn_images = []

    def emit(ev):
        if ev.get("type") == "image":
            turn_images.append({k: ev.get(k) for k in ("url", "data", "prompt")})
        if ev.get("type") == "usage":
                try:
                    u = ev.get("usage") or {}
                    usage_store.record(
                        ev.get("model_id") or "main",
                        u.get("prompt_tokens", 0),
                        u.get("completion_tokens", 0),
                        u.get("total_tokens", 0),
                        u.get("prompt_cache_hit_tokens", 0),
                    )
                except Exception:
                    pass
        # ── 长任务运行态：从事件流里捡进度 ──
        # 刻意放在 server 侧而不是 loop.py 里：loop 一行都不用改，回归面最小。
        try:
            _ty = ev.get("type")
            if _ty == "tool":
                _nm = str(ev.get("name") or "")
                _inp = ev.get("input")
                _hint = ""
                if isinstance(_inp, dict):
                    for _k in ("path", "file_path", "command", "query", "pattern"):
                        if _inp.get(_k):
                            _hint = str(_inp[_k])[:120]
                            break
                runstate.update(turn_id,
                                last_action=(("%s %s" % (_nm, _hint)).strip() if _hint else _nm),
                                bump=1)
            elif _ty == "text":
                runstate.update(turn_id, last_text=str(ev.get("text") or ""), bump=1)
            elif _ty == "done":
                runstate.update(turn_id, last_text=str(ev.get("text") or ""), force=True)
                runstate.finish(turn_id, runstate.STATUS_DONE)
            elif _ty == "aborted":
                runstate.finish(turn_id, runstate.STATUS_ABORTED, "用户中止")
            elif _ty == "error":
                runstate.update(turn_id,
                                last_text=str(ev.get("message") or ""), force=True)
                runstate.finish(turn_id, runstate.STATUS_ERROR,
                                str(ev.get("message") or "")[:200])
        except Exception:
            # 运行态只是"事后查断点"的辅助信息，绝不能因为它把主流程搞挂
            pass
        q.put(ev)

    # 直生图标记：前端生图按钮设为 true，绕过主模型直接调 Wanx
    direct_image = bool(body.get("direct_image"))
    img_prompt = body.get("image_prompt") or new_user["content"]
    img_size = body.get("image_size")

    # 继续生成标记：前端点击"继续生成"时为 true，AI 将基于已有的历史继续输出
    is_continue = bool(body.get("continue"))
    if is_continue:
        # 继续模式：不添加新用户消息，添加一个内部"请继续"的提示
        # 让 AI 从上次停止的地方继续
        new_user = {"content": "请继续刚才的回答，从你上次停下的地方接着说。", "images": []}

    def permission_callback(name, args, reason="", force=False):
        perm_id = uuid.uuid4().hex
        # 加锁创建 PENDING 条目
        with _LOCK:
            PENDING[perm_id] = {"event": threading.Event(), "decision": None}
        # force=True 表示破坏性/高风险操作，前端的"总是允许"白名单不得自动放行
        q.put({"type": "permission_request", "perm_id": perm_id, "tool": name,
               "input": args, "reason": reason or "", "force": bool(force)})
        # event.wait 不需要锁（阻塞操作）
        PENDING[perm_id]["event"].wait(timeout=600)
        # 加锁读取结果并清理条目
        with _LOCK:
            d = PENDING[perm_id].get("decision")
            del PENDING[perm_id]
        return d is True

    def plan_callback(plan_data):
        """Submit a plan for user approval. Blocks until user decides.

        ★ 三态返回（与 agent/tools/task.py 的 _plan 契约一致）：
          True  → 用户点了批准；
          False → 用户**显式**点了拒绝（他看到了计划）；
          None  → 等待超时，或事件没能送达（页面刷新/SSE 断连）——
                  这**不是**用户拒绝了方案，绝不能伪装成 False。

        旧实现是 `return d is True`，把「超时」和「显式拒绝」压成同一个
        False，agent 于是收到"❌ 计划被用户拒绝，请根据用户反馈调整方案"，
        在一个压根没人看过计划的情况下，跑去向用户索要"调整意见"——
        白烧一轮 token，用户还一头雾水（2026-09-18 实测踩到）。
        """
        plan_id = uuid.uuid4().hex
        # 加锁创建 PLAN_APPROVAL 条目
        # plan 内容一并存进来：plan_ready 是一次性 SSE 事件，页面刷新后就丢了，
        # 留着内容才能让前端重连/刷新后通过 /api/plan/pending 把它捞回来。
        with _LOCK:
            PLAN_APPROVAL[plan_id] = {"event": threading.Event(), "decision": None,
                                      "plan": plan_data, "conv_id": conv["id"],
                                      "created_at": time.time()}
        q.put({"type": "plan_ready", "plan_id": plan_id, "plan": plan_data})
        # event.wait 不需要锁（阻塞操作）
        # ★ 超时给了 3600s（原 600s）：用户可能在长任务里离开一会儿再回来，
        #   10 分钟就判「无人审批」太急；wakeup 由 plan_ready 驱动，长一点无成本。
        _timeout = float((S.config.get("agent") or {}).get("plan_approval_timeout", 3600) or 3600)
        got = PLAN_APPROVAL[plan_id]["event"].wait(timeout=_timeout)
        # 加锁读取结果并清理条目
        with _LOCK:
            ent = PLAN_APPROVAL.get(plan_id) or {}
            d = ent.get("decision")
            PLAN_APPROVAL.pop(plan_id, None)
        if not got or d is None:
            # 超时 / 通道没送达：明确告诉上层"这次没人审批"，由 _plan 决定怎么措辞
            _log(f"[Plan] 未在 {int(_timeout)}s 内收到审批（plan_id={plan_id}），按“通道无法确认”返回")
            return None
        return d is True

    def abort_check():
        # 读取本轮自己的中止标记（加锁与其它写方互斥）
        with _LOCK:
            return ABORT.get(turn_id, False)

    def inject_poll():
        """取走本轮信箱里所有待注入的插话（取走即清空，避免同一句被反复注入）。

        agent 循环在每个轮次边界调用一次。返回非空 list 时，loop 会把它们作为
        user 消息追加进 messages 并回报一条 notice —— 用户由此知道"补充确实被收到了"。
        """
        with _LOCK:
            items = INJECT.pop(turn_id, None)
        if not items:
            return []
        _log(f"[插话] conv={conv['id']} turn={turn_id} 注入 {len(items)} 条补充")
        # 逐条 emit 回执：前端据此把"插话中…"的气泡转成"已送达"。
        # 走 emit（而非 q.put）是为了让这些回执也进 _turn_notices、随会话落盘。
        for _t in items:
            try:
                emit({"type": "inject_ack", "text": _t, "at": time.time()})
            except Exception:
                pass
        return items

    # resolve the chat model: prefer an explicit per-request model_id (so a single
    # conversation can be continued by different models), fall back to global active
    runtime = copy.deepcopy(S.config)
    models = S.config.get("models") or []
    req_model_id = body.get("model_id") or S.config.get("active_model_id")
    sel = None
    if req_model_id:
        sel = next((m for m in models if m.get("id") == req_model_id), None)
    if not sel:
        sel = next((m for m in models if m.get("enabled")), None) or (models[0] if models else None)
    if sel:
        # 必须带上 proxy：键列表里漏了它，主模型在需要走代理的环境里会直接连不上
        runtime["main"] = {k: sel.get(k) for k in _MAIN_CFG_KEYS if k in sel}
        # 主模型挂掉/限流时自动降级到其它已配置模型（providers.chat 消费）
        runtime["main"]["_fallback_cfgs"] = _build_fallback_cfgs(models, sel)

    # ── 余额实时监控回调（传给 agent 循环，每轮复查一次）──
    # 返回 (stop: bool, message: str)。设计要点：
    #   * 用带 20s 缓存的 query_balance_cached，不会每轮都打服务商接口；
    #   * 再加一层"上次查询时间"节流（30s），长任务也不会被查爆；
    #   * 跨过阈值只提醒一次 —— 记住是否已提醒，同一区间不重复发，
    #     解决"一直警告、一直截断任务"的体验问题；充值回到阈值以上后
    #     自动重置，下次再跌破会再提醒一次。
    # 余额的"事前"拦截在下方（发送前），这里是"事中"监控（任务跑起来之后）。
    _bal_state = {"last_query": 0.0, "warned": False}

    def balance_watch(run_cost_cny=0.0):
        try:
            _thr = float((sel or {}).get("balance_threshold") or 0)
            if not sel or _thr <= 0:
                return False, ""
            import time as _t
            _now = _t.time()
            if _now - _bal_state["last_query"] < 30.0:
                return False, ""
            _bal_state["last_query"] = _now
            _bres = billing.query_balance_cached(sel)
            if not (_bres.get("supported") and _bres.get("ok")
                    and _bres.get("balance") is not None):
                return False, ""   # 查不到就不误判，宁可放过
            _bal = float(_bres["balance"])
            if _bal >= _thr:
                _bal_state["warned"] = False    # 已充值恢复，下次跌破可再提醒
                return False, ""
            if _bal_state["warned"]:
                # 已经提醒过一次且还没充值 —— 不再重复发、也不再打断
                return False, ""
            _bal_state["warned"] = True
            _sym = "¥" if _bres.get("currency") == "CNY" else ("$" if _bres.get("currency") == "USD" else "")
            _lbl = sel.get("label") or sel.get("id") or "当前模型"
            _msg = (f"⛔ 余额不足，已暂停任务：{_lbl} 当前余额 "
                    f"{_sym}{_bal:.2f}，低于你设的阈值 {_sym}{_thr:.2f}。\n"
                    f"已完成的部分都保留了。充值后余额回到阈值以上，"
                    f"发送任意消息即可继续；也可以在「📊 用量/余额」面板调整阈值。")
            return True, _msg
        except Exception as _e:
            _log(f"[balance_watch] 检查失败（忽略，不打断任务）: {_e}")
            return False, ""

    # ---- 余额低于阈值：直接拦截发送（服务端权威拦截）----
    thr = float((sel or {}).get("balance_threshold") or 0)
    if sel and thr > 0:
        bres = billing.query_balance_cached(sel)
        if bres.get("supported") and bres.get("ok") and bres.get("balance") is not None:
            if float(bres["balance"]) < thr:
                sym = "¥" if bres.get("currency") == "CNY" else ("$" if bres.get("currency") == "USD" else "")
                msg = (f"⛔ 余额不足，已拦截发送：当前余额 {sym}{float(bres['balance']):.2f} "
                       f"低于阈值 {sym}{thr:.2f}。请充值，或在「📊 用量/余额」面板调高阈值。")
                # 本轮不会真正开始（没有 worker），必须清掉登记，否则泄漏
                _unregister_turn(conv["id"], turn_id)
                blocked_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

                def blocked_gen():
                    yield f"data: {json.dumps({'type': 'error', 'message': msg, 'code': 'balance_blocked'}, ensure_ascii=False)}\n\n"
                    yield f"data: {json.dumps({'type': 'stream_end'}, ensure_ascii=False)}\n\n"

                return Response(blocked_gen(), mimetype="text/event-stream", headers=blocked_headers)

    # ---- 后台异步 Agent：任务在独立线程跑，前端通过通知 SSE 接收完成事件 ----
    # 这样用户在后台任务运行期间仍可继续聊（原 chat SSE 已关闭）。
    if body.get("background"):
        task_id = uuid.uuid4().hex[:12]
        allow_write = bool((S.config.get("background") or {}).get("allow_write", False))
        bg_buf = []
        # 转后台：前台 turn 不会再有 worker 收尾（后面直接 return bgen()），
        # 先清掉前台登记，给后台任务登记自己的 turn（整会话 abort 能命中它）
        _unregister_turn(conv["id"], turn_id)
        bg_turn_id = uuid.uuid4().hex
        _register_turn(conv["id"], bg_turn_id)
        with _LOCK:
            BG_TURNS.add(bg_turn_id)

        def bemit(ev):
            if ev.get("type") == "usage":
                try:
                    u = ev.get("usage") or {}
                    usage_store.record(ev.get("model_id") or "main",
                                       u.get("prompt_tokens", 0), u.get("completion_tokens", 0),
                                       u.get("total_tokens", 0),
                                       u.get("prompt_cache_hit_tokens", 0))
                except Exception:
                    pass
            # ★ 后台任务的活动必须实时可见（2026-09-19"又停了"：后台跑 8 分钟 UI 纹丝
            #   不动、任务列表冻结、通知零条——bemit 原来只攒 bg_buf（仅收尾判产出用），
            #   运行期间前端零感知，用户必然以为卡死）。现在把用户可感知的事件实时
            #   广播到通知流（浏览器常开的 /api/notifications，notify_all 扇出）：
            #     notice      → 进度/审查/续写/限流提醒（前端 toast）
            #     todo_update → 任务面板实时刷新
            #     tool        → 状态栏显示当前工具（剥离 output/input 大载荷）
            #     error       → 失败必须立刻吭声
            #   text/thinking/tool_calls 不转发：量大且通知流只放摘要级信息；
            #   事件带 background/conversation_id/task_id，前端据此区分与归属。
            _t = ev.get("type")
            if _t in ("notice", "todo_update", "error", "tool"):
                try:
                    fwd = {"type": _t, "background": True,
                           "conversation_id": conv["id"], "task_id": task_id}
                    if _t == "notice":
                        fwd["text"] = ev.get("text", "")
                    elif _t == "todo_update":
                        fwd["todos"] = ev.get("todos") or []
                    elif _t == "tool":
                        fwd.update({"name": ev.get("name"), "status": ev.get("status"),
                                    "input": ev.get("input") or {},
                                    "tool_id": ev.get("tool_id")})
                    elif _t == "error":
                        fwd["message"] = ev.get("message", "")
                    notify_all(fwd)
                except Exception:
                    pass  # 转发失败绝不影响任务本身
            with _LOCK:
                # 后台任务可能跑很久，事件无上限地攒着会持续增长直到 OOM。
                # 只保留最近 N 条（bg_buf 仅用于收尾时判定是否有产出）。
                bg_buf.append(ev)
                if len(bg_buf) > 500:
                    del bg_buf[:250]

        def bperm(name, args):
            # 只读工具自动放行；写/执行类受 config.background.allow_write 控制
            if name in READONLY_TOOLS:
                return True
            return allow_write

        def bplan(plan_data):
            return True

        def babort():
            # 原先恒为 False，后台任务点了中止也停不下来，只能等它自然跑完。
            # 后台任务有自己的 turn 登记：不带 turn_id 的整会话 abort 能命中它。
            with _LOCK:
                return ABORT.get(bg_turn_id, False)

        def bg_worker():
            # ★ 产出共享容器（2026-09-19 根治）：之前 run_agent 抛异常时 produced
            #   是内部局部变量，server 只能拿到 [user]，跑了几十轮的产出整段丢失。
            #   传入容器后异常分支也能保留全部已产出消息，落盘不丢内容。
            _produced_box = []
            try:
                # 后台任务**不支持插话**（inject_poll 不传）：它在独立线程跑、前端
                # 的 chat SSE 已关闭，没有承载"插话回执"的通道；用户要补充信息，
                # 正常做法是等通知或直接发新消息。这不是漏改。
                produced = agent_loop.run_agent(
                    new_user, history, project_dir, runtime, bemit, bperm, babort,
                    conv_id=conv["id"], plan_callback=bplan, balance_watch=balance_watch,
                    produced_out=_produced_box, turn_id=bg_turn_id,
                    conv_meta=conv)  # ★ Bug #4 修：传 conv 引用
            except Exception as e:
                try:
                    friendly = agent_loop._friendly_error(e)
                except Exception:
                    friendly = str(e)
                # 异常时保留容器里已产出的全部消息（至少含 user_msg + 已完成轮次），
                # 而不是像旧代码那样重置成只有 user 一条。
                produced = list(_produced_box) or [
                    {"role": "user", "content": new_user.get("content", "")}]
                notify_all({"type": "notice", "text": f"⚠️ 后台任务失败：{friendly}"})
            # 落盘：以磁盘最新内容为底，追加本次任务产出，避免覆盖并发前台轮次
            _now = time.time()
            turn_model = (sel or {}).get("id") or "main"
            for m in produced:
                if m.get("role") == "assistant":
                    m["model_id"] = turn_model
                if "timestamp" not in m:
                    m["timestamp"] = _now
            latest = load_conversation(conv["id"]) or conv
            base = latest.get("messages", []) if isinstance(latest, dict) else []
            conv["messages"] = base + produced
            conv["last_model_id"] = turn_model
            conv["updated_at"] = time.time()
            save_conversation(conv)
            summary = ""
            for m in reversed(produced):
                if m.get("role") == "assistant":
                    summary = (m.get("content") or "")[:140]
                    break
            notify_all({"type": "background_done", "task_id": task_id,
                        "conversation_id": conv["id"], "summary": summary,
                        "allow_write": allow_write})

        def _bg_wrapped():
            # 收尾清理后台 turn 登记（无论成功、失败还是被中止）
            try:
                bg_worker()
            finally:
                _unregister_turn(conv["id"], bg_turn_id)

        threading.Thread(target=_bg_wrapped, daemon=True).start()

        def bgen():
            yield f"data: {json.dumps({'type': 'conv_created', 'conversation_id': conv['id'], 'turn_id': turn_id}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'background_started', 'task_id': task_id, 'turn_id': bg_turn_id}, ensure_ascii=False)}\n\n"
            note = "🚀 已转入后台运行，完成后会通知你"
            if not allow_write:
                note += "（写/执行类工具本次被禁止，需在设置开启 background.allow_write）"
            yield f"data: {json.dumps({'type': 'notice', 'text': note}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'stream_end'}, ensure_ascii=False)}\n\n"

        return Response(bgen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def worker():
        # /clear 需要在本函数内重新绑定外层的 history（让清空真正生效），
        # 没有 nonlocal 的话这里的赋值会变成 worker 的局部变量，
        # 反而让后面读取 history 的那一行抛 UnboundLocalError。
        nonlocal history
        try:
            # ── Slash command expansion ──
            raw_text = new_user.get("content", "")
            # Load user-defined custom slash commands from project config
            custom_commands = {}
            custom_cmd_path = os.path.join(project_dir, ".agentstudio", "slash_commands.json")
            if os.path.isfile(custom_cmd_path):
                try:
                    import json as _json_custom
                    with open(custom_cmd_path, "r", encoding="utf-8") as f:
                        raw_custom = _json_custom.load(f)
                    if isinstance(raw_custom, dict):
                        for k, v in raw_custom.items():
                            # Normalize: ensure keys start with /
                            if not k.startswith("/"):
                                k = "/" + k
                            if isinstance(v, str):
                                custom_commands[k] = v
                            elif isinstance(v, dict) and "prompt" in v:
                                custom_commands[k] = v["prompt"]
                except Exception:
                    pass

            # Build the full command list: built-in + custom (custom overrides built-in)
            builtin_commands = ['/fix', '/explain', '/test', '/refactor', '/review', '/compress', '/clear', '/help']
            all_command_names = builtin_commands + [c for c in custom_commands.keys() if c not in builtin_commands]

            slash_cmd = None
            raw_stripped = raw_text.strip()
            for cmd in all_command_names:
                if raw_stripped.startswith(cmd + ' ') or raw_stripped == cmd:
                    slash_cmd = cmd
                    break

            slash_prompts = {
                '/fix': "请检查并修复当前项目中的错误。先用 SearchCodebase 搜索相关代码，定位问题，然后用 Edit 工具修复。修复后说明你改了什么以及为什么。",
                '/explain': "请解释以下代码或概念。先用 SearchCodebase 搜索相关代码，然后清晰地解释其工作原理、设计意图和关键细节。",
                '/test': "请为指定功能编写测试。先搜索相关代码理解接口，然后编写覆盖主要场景的测试用例。",
                '/refactor': "请重构指定代码。先搜索理解当前实现，然后在不改变功能的前提下提升代码质量（可读性、性能、结构）。说明重构前后的对比。",
                '/review': "请审查代码。调用 CodeReview 工具对当前项目的变更进行代码审查，检查 bug、安全问题、性能问题和代码质量。审查完成后给出总结和改进建议。",
                '/compress': "请总结到目前为止的对话内容，压缩上下文以便后续继续讨论。",
                '/clear': None,
                '/help': None,
            }
            # Merge custom commands (override built-in if same name)
            slash_prompts.update(custom_commands)

            if slash_cmd == '/clear':
                # 必须同时清空 history：它持有的是旧 list 对象的引用，
                # 只给 conv["messages"] 重新绑定空 list，下面 `history + produced`
                # 又会把整段旧历史拼回来落盘，/clear 等于完全没生效。
                history = []
                conv["messages"] = []
                save_conversation(conv)
                emit({"type": "text", "text": "🧹 对话已清空，开始全新对话。"})
                _ts = time.time()
                produced = [
                    {"role": "user", "content": raw_text, "timestamp": _ts},
                    {"role": "assistant", "content": "🧹 对话已清空，开始全新对话。", "timestamp": _ts},
                ]
            elif slash_cmd == '/help':
                help_text = "📋 **可用命令：**\n\n" \
                    "| 命令 | 说明 |\n|---|---|\n" \
                    "| /fix | 搜索并修复代码错误 |\n" \
                    "| /explain | 解释代码或概念 |\n" \
                    "| /test | 编写测试用例 |\n" \
                    "| /refactor | 重构代码 |\n" \
                    "| /review | 审查代码变更 |\n" \
                    "| /compress | 压缩对话上下文 |\n" \
                    "| /clear | 清空对话 |\n" \
                    "| /help | 显示帮助 |\n\n" \
                    "也可使用 @file:路径 引用文件，@codebase:查询 搜索代码库。"
                emit({"type": "text", "text": help_text})
                _ts = time.time()
                produced = [
                    {"role": "user", "content": raw_text, "timestamp": _ts},
                    {"role": "assistant", "content": help_text, "timestamp": _ts},
                ]
            elif slash_cmd and slash_cmd in slash_prompts:
                prompt = slash_prompts[slash_cmd]
                user_extra = raw_text[len(slash_cmd):].strip()
                if user_extra:
                    new_user["content"] = f"{prompt}\n\n用户附加说明：{user_extra}"
                else:
                    new_user["content"] = prompt

            # ── @-mention context expansion ──
            raw_text = new_user.get("content", "")
            expanded_parts = []
            import re as _re_mod
            for m in _re_mod.finditer(r'@file:(\S+)', raw_text):
                # 必须做越界校验：@file:../../../../etc/passwd 会被原样 join
                # 并读进 prompt，属于任意文件读取 + 提示词注入
                fp, perr = _resolve_in_project(m.group(1), project_dir)
                if perr:
                    continue
                if os.path.isfile(fp):
                    try:
                        with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                            content = f.read()[:8000]
                        expanded_parts.append(f"\n--- @file:{m.group(1)} ---\n{content}\n--- end ---")
                    except Exception:
                        pass
            for m in _re_mod.finditer(r'@folder:(\S+)', raw_text):
                folder_path, perr = _resolve_in_project(m.group(1), project_dir)
                if perr:
                    continue
                if os.path.isdir(folder_path):
                    try:
                        from agent.ignore import load_ignore
                        is_ignored = load_ignore(project_dir)
                        file_contents = []
                        total_chars = 0
                        max_total = 12000  # 单个 folder 最多 12k 字符
                        max_files = 20
                        count = 0
                        for root, dirs, fnames in os.walk(folder_path):
                            # 过滤忽略的目录
                            dirs[:] = [d for d in dirs if not is_ignored(
                                os.path.relpath(os.path.join(root, d), project_dir).replace("\\", "/"))]
                            for fn in sorted(fnames):
                                if count >= max_files or total_chars >= max_total:
                                    break
                                fp = os.path.join(root, fn)
                                rel = os.path.relpath(fp, project_dir).replace("\\", "/")
                                if is_ignored(rel):
                                    continue
                                # 只读取文本文件
                                ext = os.path.splitext(fn)[1].lower()
                                text_exts = {'.py','.js','.ts','.tsx','.jsx','.json','.md','.txt','.yaml','.yml','.toml','.ini','.cfg','.css','.scss','.less','.html','.vue','.svelte','.sql','.sh','.bat','.ps1','.go','.rs','.java','.kt','.c','.cpp','.h','.rb','.php','.swift'}
                                if ext not in text_exts:
                                    continue
                                try:
                                    with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                                        content = f.read()
                                    # 每个文件最多 2000 字符
                                    if len(content) > 2000:
                                        content = content[:2000] + "\n... (truncated)"
                                    file_contents.append(f"\n--- {rel} ---\n{content}\n--- end ---")
                                    total_chars += len(content)
                                    count += 1
                                except Exception:
                                    continue
                            if count >= max_files or total_chars >= max_total:
                                break
                        if file_contents:
                            header = f"\n═══ @folder:{m.group(1)} ({count} files, ~{total_chars} chars) ═══\n"
                            expanded_parts.append(header + "\n".join(file_contents) + f"\n═══ end of @folder:{m.group(1)} ═══\n")
                    except Exception:
                        pass
            for m in _re_mod.finditer(r'@codebase:(\S+)', raw_text):
                try:
                    from agent.codeindex import search_codebase
                    results = search_codebase(project_dir, m.group(1), top_k=5, config=S.config)
                    if results:
                        ctx = "\n--- @codebase search results ---\n"
                        for r in results:
                            ctx += f"\n{r['path']}:{r['start_line']} (score={r['score']})\n{r.get('preview','')[:500]}\n"
                        ctx += "--- end ---\n"
                        expanded_parts.append(ctx)
                except Exception:
                    pass
            # ── $skill-name: explicit skill invocation ──
            for m in _re_mod.finditer(r'\$([a-zA-Z][\w-]*)', raw_text):
                skill_id = m.group(1).lower()
                try:
                    from agent.context import load_available_skills
                    skills = load_available_skills(project_dir)
                    skill = skills.get(skill_id)
                    if skill:
                        ctx = (
                            f"\n═══ Skill: {skill['name']} ═══\n"
                            f"{skill['content']}\n"
                            f"═══ end of skill ═══\n"
                        )
                        expanded_parts.append(ctx)
                except Exception:
                    pass
            if expanded_parts:
                new_user["content"] = raw_text + "\n" + "\n".join(expanded_parts)
            # ★ 实时保存：先把用户消息写入磁盘，避免生成过程中刷新页面导致消息丢失、
            #   显示空白欢迎页（看起来像"会话进不去"）。
            if not is_continue and slash_cmd not in ('/clear', '/help'):
                try:
                    _ts = time.time()
                    _user_msg = {
                        "role": "user",
                        "content": new_user.get("content", ""),
                        "images": new_user.get("images") or [],
                        "timestamp": _ts,
                    }
                    conv["messages"] = history + [_user_msg]
                    conv["updated_at"] = _ts
                    save_conversation(conv)
                except Exception as _e:
                    _log(f"[实时保存-用户消息] 失败: {type(_e).__name__}: {_e}")
            if slash_cmd in ('/clear', '/help'):
                pass  # already handled above, skip agent loop
            elif direct_image:
                # 直生图：绕过 LLM，直接调 Wanx（不依赖主模型工具调用能力）
                img_cfg = S.config.get("image") or {}
                if not img_cfg.get("api_key"):
                    raise RuntimeError("未配置生图 key（设置 → 图片生成 → API Key）")
                emit({"type": "text", "text": f"🎨 正在生成图片：{img_prompt[:80]}"})
                try:
                    urls = providers.generate_image(img_cfg, img_prompt, size=img_size, n=1)
                except Exception as e:
                    raise RuntimeError(f"{type(e).__name__}: {e}") from e
                for u in urls:
                    try:
                        data = providers.fetch_image_b64(u)
                    except Exception:
                        data = u
                    emit({"type": "image", "url": u, "data": data, "prompt": img_prompt})
                emit({"type": "text", "text": f"✅ 已生成 {len(urls)} 张图片（{img_size or '1024*1024'}）"})
                _ts = time.time()
                produced = [
                    {"role": "user", "content": new_user["content"], "images": new_user.get("images") or [], "timestamp": _ts},
                    {"role": "assistant", "content": f"已为您生成图片：{img_prompt}", "images": turn_images, "timestamp": _ts},
                ]
            else:
                # ★ 2026-09-24 审核修复：把 is_continue 传给 run_agent，
                #   让 _run_agent_inner 在第一轮把上轮 todo 状态注入 messages。
                #   否则手动「继续」=模型啥都看不到、"请继续刚才的回答"只是空话。
                produced = agent_loop.run_agent(new_user, history, project_dir, runtime,
                                               emit, permission_callback, abort_check,
                                               conv_id=conv["id"], plan_callback=plan_callback,
                                               balance_watch=balance_watch,
                                               inject_poll=inject_poll, turn_id=turn_id,
                                               is_continue=is_continue,
                                               conv_meta=conv)  # ★ Bug #4 修：传 conv 引用，loop.py 会原地写 auto_continue_count
        except Exception as e:
            # ★ 以前这里只抛一句原始异常（如 "PermissionError: [WinError 32]..."）
            #   就结束，用户根本看不懂、也不知道该怎么办——表现为"AI 突然停了啥也不说"。
            #   改为：人话原因 + 可执行的下一步建议；并且保住用户这条消息，
            #   否则 produced=[] 会让用户的提问连历史都进不去，刷新页面就消失了。
            try:
                friendly = agent_loop._friendly_error(e)
            except Exception:
                friendly = str(e)
            q.put({"type": "notice", "text": f"⚠️ 执行中断：{friendly}"})
            q.put({"type": "error", "message": f"{friendly}\n\n原始信息：{type(e).__name__}: {e}"})
            produced = [{
                "role": "user",
                "content": new_user.get("content", ""),
                "images": new_user.get("images") or [],
                "timestamp": time.time(),
            }]
        # attach generated images to the assistant message that called ImageGen
        if turn_images:
            for m in produced:
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    if any(tc["function"]["name"] == "ImageGen" for tc in m["tool_calls"]):
                        m["images"] = turn_images
                        # 只截断 ImageGen 自己的 tool 结果。原写法按"本轮所有
                        # tool_call_id"匹配，会把同一轮里并行执行的其它工具
                        # （Read / Bash 等）输出一并抹掉，模型下一轮就看不到
                        # 那些结果了。
                        img_ids = {tc["id"] for tc in m["tool_calls"]
                                   if tc["function"]["name"] == "ImageGen"}
                        for tm in produced:
                            if tm.get("role") == "tool" and tm.get("tool_call_id") in img_ids:
                                tm["content"] = "[已生成图片，见上方消息]"
                        break
        # tag each produced turn with the model that generated it, so a single
        # conversation can visibly mix multiple models (and resume under any of them)
        turn_model = (sel or {}).get("id") or "main"
        _now = time.time()
        for m in produced:
            if m.get("role") == "assistant":
                m["model_id"] = turn_model
            if "timestamp" not in m:
                m["timestamp"] = _now
        conv["last_model_id"] = turn_model
        conv["messages"] = history + produced
        conv["updated_at"] = time.time()
        # save_conversation 若抛异常，worker 会在发 stream_end 之前死掉。
        # （gen() 的 q.get 现已加 timeout=15 + keepalive，不会永久阻塞；
        #  但 stream_end 仍必须兜底送达，否则前端收不到结束标记。）
        # 这里兜底保证 stream_end 一定送达。
        try:
            save_conversation(conv)
            q.put({"type": "saved", "conversation_id": conv["id"]})
        except Exception as e:
            _log(f"[保存会话] 失败: {type(e).__name__}: {e}")
            q.put({"type": "error", "message": f"保存会话失败: {e}"})
        q.put({"type": "stream_end"})

    def _worker_wrapped():
        # 包一层：无论 worker 正常结束、异常还是 /clear 分支退出，
        # 都要清掉本轮的 turn 登记，否则 ACTIVE_TURNS / ABORT 会缓慢泄漏
        try:
            worker()
        finally:
            # 兜底收尾：正常路径会先 finish(done/aborted/error)，这里 finish 会
            # 发现记录已被取走而直接返回；只有"异常退出、没人显式收尾"时才生效，
            # 避免留下一条永远 running 的幽灵记录。
            try:
                runstate.finish(turn_id, runstate.STATUS_ERROR, "worker 异常结束")
            except Exception:
                pass
            leftover = _unregister_turn(conv["id"], turn_id)
            if leftover:
                # ★ 插话晚到竞态：POST /api/inject 时 turn 还在登记里（POST 成功），
                #   但 worker 紧接着跑完了，文本没人取。绝不能静默丢——
                #   明确告诉前端"这条没送进去"，让它把气泡标红、提示用户重发。
                q.put({"type": "inject_rejected",
                       "reason": f"任务已结束，{len(leftover)} 条插话没来得及被 AI 取走（请作为新消息重新发送）",
                       "texts": leftover})

    threading.Thread(target=_worker_wrapped, daemon=True).start()

    def gen():
        # SSE 流式生成器：异常时发送 error 事件后优雅退出，避免连接异常断开
        # ★ 心跳 keepalive（2026-09-25 主人"任务没结束前端这边就结束了"）：
        #   模型调用/子 Agent 长时间无输出时，q.get() 会永久阻塞，SSE 连接
        #   因长期空闲被浏览器/代理/网关断开，前端误以为任务结束。
        #   每 15 秒 yield 一条 SSE comment（: keepalive），浏览器只收字节、
        #   不触发 onmessage，但能维持连接。
        try:
            while True:
                try:
                    ev = q.get(timeout=15)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if ev.get("type") == "stream_end":
                    break
        except Exception as e:
            # 生成器异常：发送错误事件通知前端，然后发送 stream_end 正常结束
            error_payload = json.dumps(
                {"type": "error", "message": f"{type(e).__name__}: {e}"},
                ensure_ascii=False,
            )
            yield f"data: {error_payload}\n\n"
            end_payload = json.dumps({"type": "stream_end"}, ensure_ascii=False)
            yield f"data: {end_payload}\n\n"

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@bp.route("/api/permission", methods=["POST"])
def api_permission():
    body = request.json or {}
    perm_id = body.get("perm_id")
    decision = body.get("decision")  # true / false
    # 加锁读取并更新 PENDING 条目
    with _LOCK:
        pend = PENDING.get(perm_id)
        if pend:
            pend["decision"] = bool(decision)
            pend["event"].set()
            return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "unknown perm_id"})

@bp.route("/api/plan/pending", methods=["GET"])
def api_plan_pending():
    """列出当前所有"等待用户审批"的计划。

    存在的理由：`plan_ready` 是随聊天 SSE 一次性下发的事件，用户刷新页面、
    切标签或断线重连之后，那个弹窗就再也回不来了 —— 而 agent 正在
    plan_callback 里阻塞等待（最长 plan_approval_timeout 秒）。结果是两边
    互相干等：agent 等审批，用户不知道有东西在等他。
    前端在启动 / 重连 / 切换会话时拉这个接口，把漏掉的计划补弹出来。

    可选 query: conversation_id —— 只看某个会话的待审批计划。
    """
    cid = (request.args.get("conversation_id") or "").strip()
    with _LOCK:
        items = []
        for pid, ent in PLAN_APPROVAL.items():
            if cid and ent.get("conv_id") != cid:
                continue
            items.append({
                "plan_id": pid,
                "plan": ent.get("plan") or {},
                "conversation_id": ent.get("conv_id"),
                "created_at": ent.get("created_at"),
            })
    # 新的排前面
    items.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return jsonify({"ok": True, "plans": items})

@bp.route("/api/plan", methods=["POST"])
def api_plan_approve():
    """Approve or reject a plan submitted by the agent."""
    body = request.json or {}
    plan_id = body.get("plan_id")
    decision = body.get("decision")  # true=approve, false=reject
    # 加锁读取并更新 PLAN_APPROVAL 条目
    with _LOCK:
        pa = PLAN_APPROVAL.get(plan_id)
        if pa:
            pa["decision"] = bool(decision)
            pa["event"].set()
            return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "unknown plan_id"})

@bp.route("/api/chat/abort/<cid>", methods=["POST"])
def api_abort(cid):
    """中止一轮（或整个会话的全部活跃轮次）。

    - 带 turn_id（body JSON）→ 只停那一轮：多标签打开同一会话时，
      各标签只停自己发出的请求，互不干扰；
    - 不带 turn_id → 兼容旧语义，停掉该会话所有活跃轮次（含后台任务）。
    """
    # 旧客户端可能不带 JSON body（fetch 无 Content-Type），silent 避免 415
    body = request.get_json(silent=True) or {}
    tid = body.get("turn_id")
    with _LOCK:
        if tid:
            ABORT[tid] = True
        else:
            for active_tid in ACTIVE_TURNS.get(cid, set()):
                ABORT[active_tid] = True
    return jsonify({"ok": True})

@bp.route("/api/inject", methods=["POST"])
def api_inject():
    """插话（追加对话）：给正在执行的那一轮补充信息，不打断它。

    语义与 /api/chat/agent 的区别很关键：
      - /api/chat/agent 开一轮新的 agent 运行；
      - /api/inject **不开**新一轮，只把文本塞进该轮的信箱，由 agent 循环在
        下一个轮次边界（即将调用模型之前）取走，作为一条 user 消息追加进
        messages —— 于是模型带着这条补充继续回答**原来的问题**。

    为什么按 turn_id 而不是 conv_id：用户可能在 A 标签页跑着任务、同时在 B 标签页
    看同一个会话。按会话投递会把 B 的补充塞进 A 的任务里，和 ABORT 当初踩的是同一个坑。

    返回 ok=False 是**正常结果**而非异常：那一轮恰好已经结束（turn_id 已被清理）时，
    正确做法是告诉用户"这条没送进去"，让他作为新消息发送 —— 绝不能假装成功。
    """
    body = request.json or {}
    cid = body.get("conversation_id") or ""
    tid = body.get("turn_id") or ""
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "补充内容为空"}), 400
    if len(text) > MAX_INJECT_CHARS:
        return jsonify({"ok": False,
                        "error": f"补充内容过长（{len(text)} 字，上限 {MAX_INJECT_CHARS} 字）"}), 400
    with _LOCK:
        # turn_id 缺失时退化为"该会话唯一活跃轮"（只有一个时才能确定投给谁）；
        # 有多个活跃轮却让调用方瞎猜，宁可明确拒绝。
        if not tid:
            actives = list(ACTIVE_TURNS.get(cid, set()))
            if len(actives) == 1:
                tid = actives[0]
            elif len(actives) > 1:
                return jsonify({"ok": False,
                                "error": "该会话有多个任务在跑，无法确定插话目标（请刷新页面后重试）"}), 409
        if not tid or tid not in ACTIVE_TURNS.get(cid, set()):
            return jsonify({"ok": False,
                            "error": "这一轮已经结束了，插话没有落脚点（请直接作为新消息发送）"}), 409
        if tid in BG_TURNS:
            # 后台任务明确不支持插话：它跑在独立线程，没有实时回执通道，
            # "收下但用户永远看不到回执"和静默丢失一样糟。
            return jsonify({"ok": False,
                            "error": "后台任务暂不支持插话（无实时回执通道）。请等任务完成通知后再发新消息"}), 409
        INJECT.setdefault(tid, []).append(text)
        _log(f"[插话] conv={cid} turn={tid} 已入信箱（{len(text)} 字，待注入 {len(INJECT[tid])} 条）")
    return jsonify({"ok": True, "turn_id": tid})

def _find_interrupted_run(turn_id, conv_id=""):
    for r in runstate.list_interrupted(conv_id=conv_id or None, limit=200):
        if str(r.get("turn_id")) == str(turn_id):
            return r
    return None


@bp.route("/api/runs/interrupted", methods=["GET"])
def api_runs_interrupted():
    """列出被中断的长任务，供前端弹「继续」卡片。"""
    cid = request.args.get("conv_id") or ""
    try:
        items = runstate.list_interrupted(conv_id=cid or None)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify({"runs": items, "count": len(items)})


@bp.route("/api/runs/live", methods=["GET"])
def api_runs_live():
    """运行中 run 的实时快照（耗时/token/成本/当前工具/卡住告警）。

    供前端运行监控药丸轮询：无运行中任务时返回空列表，前端据此隐藏 UI。
    """
    try:
        runs = observability.active_snapshots()
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify({"runs": runs, "count": len(runs)})


@bp.route("/api/runs/<turn_id>/resume", methods=["POST"])
def api_runs_resume(turn_id):
    """把断点翻译成一条「继续」指令文本，交回前端发送。

    刻意不在这里自动开新一轮：中断时的上下文未必可信（半截工具输出、未落盘的
    diff、做到一半的编辑），让机器自己接着跑容易在错误前提上狂奔。这里只负责
    把"做到哪了"摆清楚，按不按下发送键由用户决定。
    """
    body = request.json or {}
    cid = body.get("conversation_id") or request.args.get("conv_id") or ""
    rec = _find_interrupted_run(turn_id, cid)
    if not rec:
        return jsonify({"error": "找不到这条未完成的任务（可能已被清理或已恢复）"}), 404
    # ★ 子任务断点并入续跑指令（2026-09-23）：主任务的 resume 只知道"做到哪"，
    #   不知道"派出去的子任务各自做到哪"。没有这一段，续跑会把已跑 20 轮的
    #   子任务从零重做。summarize_for_resume 只摆事实 + 给建议，不自动续跑，
    #   与"由用户决定要不要继续"的哲学一致。
    resume_text = runstate.build_resume_prompt(rec)
    try:
        _sub_sum = substate.summarize_for_resume(rec.get("conv_id", ""), str(turn_id))
        if _sub_sum:
            resume_text = resume_text + "\n" + _sub_sum
    except Exception:
        pass  # 子任务断点只是辅助信息，取不到不影响主任务续跑
    return jsonify({
        "ok": True,
        "conversation_id": rec.get("conv_id", ""),
        "turn_id": str(turn_id),
        "resume_text": resume_text,
        "run": rec,
    })


@bp.route("/api/runs/<turn_id>/discard", methods=["POST"])
def api_runs_discard(turn_id):
    """用户选择「放弃」：删掉记录，不再提示。"""
    try:
        ok = runstate.discard(turn_id)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify({"ok": bool(ok)})

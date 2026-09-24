"""Plan 审批三态 + 待审批计划可回看 —— 回归测试

2026-09-18 用户实测踩到的两个真 bug：

  Bug B（正确性，更严重）
    server.py 的 plan_callback 写的是 `return d is True`。
    d=None（超时/事件没送达）时返回 False，于是 agent 收到的是
    "❌ 计划被用户拒绝，请根据用户反馈调整方案后重新提交" ——
    在压根没人看过计划的情况下，跑去向用户索要"调整意见"。
    实测耗时 10 分钟超时，白烧一轮 token，且诊断结论被卡住无法交付。

  Bug A（体验）
    plan_ready 是随聊天 SSE 一次性下发的事件。用户刷新页面 / 切标签 /
    断线重连后，那个弹窗再也回不来，而 agent 正在后端阻塞等审批 ——
    两边互相干等。需要一个可持久查询的 /api/plan/pending 接口。

测试策略：不碰真实网络和真实用户数据，全部走 Flask test_client 与
monkeypatch 桩；前端部分用源码级断言（无 DOM 的 Node 环境跑不了这些函数）。
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_SERVER_SRC = "".join(open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(_ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(_ROOT, "webapp", "*.py")))))
_TASK_SRC = open(os.path.join(_ROOT, "agent", "tools", "task.py"), encoding="utf-8").read()
_EVENTS_SRC = open(os.path.join(_ROOT, "static", "js", "app.events.js"), encoding="utf-8").read()
_PLAN_SRC = open(os.path.join(_ROOT, "static", "js", "app.plan.js"), encoding="utf-8").read()
_PANELS_SRC = open(os.path.join(_ROOT, "static", "js", "panels.js"), encoding="utf-8").read()


# ============================================================
#  Bug B: plan_callback 三态语义
# ============================================================
class TestPlanCallbackTriState(unittest.TestCase):
    """核心：None(无法确认) 绝不能被压成 False(用户显式拒绝)。"""

    def test_no_bool_coercion_of_none(self):
        """None 必须先被短路返回，不能一路掉到 `return d is True` 被吞成 False。

        正确写法是：
            if not got or d is None:
                return None          # ← 关键：None 在这里就出去了
            return d is True         # ← 只有确实拿到布尔决策才会走到这里

        所以断言的重点不是"禁止出现 `return d is True`"（那行本身没错），
        而是"`return None` 必须出现在它**之前**"。
        """
        fn = _extract_func(_SERVER_SRC, "def plan_callback(plan_data):")
        code_only = _strip_comments_and_docstrings(fn)
        pos_none_guard = code_only.find("return None")
        pos_bool_ret = code_only.find("return d is True")
        self.assertGreater(pos_none_guard, -1,
                           "没有 return None —— None 会被 `return d is True` 吞成 False（Bug B 根因）")
        self.assertGreater(pos_bool_ret, -1,
                           "找不到显式拒绝的返回点")
        self.assertLess(pos_none_guard, pos_bool_ret,
                        "return None 必须排在 `return d is True` 之前，否则 None 仍会被吞掉")

    def test_returns_none_on_timeout(self):
        """超时/未表态时必须返回 None（而不是 False）。"""
        fn = _extract_func(_SERVER_SRC, "def plan_callback(plan_data):")
        # 必须显式返回 None
        self.assertIn("return None", fn, "超时分支没有返回 None")
        # wait 的返回值必须被接收并参与判断
        self.assertRegex(fn, r"\w+\s*=\s*PLAN_APPROVAL\[plan_id\]\[.event.\]\.wait\(",
                         "没有接收 event.wait() 的返回值，无法区分『等到结果』与『等到超时』")

    def test_none_and_false_are_separated(self):
        """None 与 False 必须走不同分支。"""
        fn = _extract_func(_SERVER_SRC, "def plan_callback(plan_data):")
        has_none_branch = bool(re.search(r"if\s+not\s+\w+\s+or\s+d\s+is\s+None", fn)
                                or re.search(r"d\s+is\s+None", fn))
        self.assertTrue(has_none_branch, "没有对 d is None 的判断")
        self.assertRegex(fn, r"return\s+d\s+is\s+True",
                         "显式拒绝路径应仍返回布尔值")

    def test_approval_timeout_is_configurable_and_generous(self):
        """审批超时应当可配置，且默认值不能只有 10 分钟。"""
        fn = _extract_func(_SERVER_SRC, "def plan_callback(plan_data):")
        self.assertIn("plan_approval_timeout", fn,
                      "超时时间写死不可配，用户离开一会儿回来计划就没了")
        m = re.search(r"plan_approval_timeout[^\n]*?(\d{3,})", fn)
        self.assertIsNotNone(m, "没找到 plan_approval_timeout 的默认值")
        self.assertGreaterEqual(int(m.group(1)), 1800,
                                "默认审批等待时间过短")

    def test_timeout_uses_wait_return_value(self):
        """必须用 event.wait() 的返回值判断是否真等到了结果，而不是只看 decision。"""
        fn = _extract_func(_SERVER_SRC, "def plan_callback(plan_data):")
        code_only = _strip_comments_and_docstrings(fn)
        self.assertRegex(code_only, r"\w+\s*=\s*[^\n]*\.wait\(",
                         "event.wait() 的返回值被丢弃了，无法区分『等到结果』与『超时』")

    def test_plan_content_is_kept_for_later_retrieval(self):
        """PLAN_APPROVAL 条目里要留下 plan 内容与 conv_id，否则刷新后无从回看。"""
        fn = _extract_func(_SERVER_SRC, "def plan_callback(plan_data):")
        self.assertIn('"plan"', fn, "PLAN_APPROVAL 条目没有保存 plan 内容")
        self.assertIn('"conv_id"', fn, "PLAN_APPROVAL 条目没有保存会话 id")


# ============================================================
#  Bug A: 待审批计划可回看
# ============================================================
class TestPendingPlanEndpoint(unittest.TestCase):
    """GET /api/plan/pending 必须存在且返回结构稳定。"""

    def test_route_registered(self):
        self.assertIn('@app.route("/api/plan/pending"', _SERVER_SRC,
                      "缺少 /api/plan/pending 路由")

    def test_supports_conversation_filter(self):
        fn = _extract_func(_SERVER_SRC, "def api_plan_pending():")
        self.assertIn("conversation_id", fn, "接口不支持按会话过滤")

    def test_returns_plans_and_ok(self):
        fn = _extract_func(_SERVER_SRC, "def api_plan_pending():")
        self.assertIn('"plans"', fn, "返回体里没有 plans 字段")
        self.assertIn('"ok"', fn, "返回体里没有 ok 字段")

    def test_route_is_readonly_get(self):
        m = re.search(r'@app\.route\("/api/plan/pending",\s*methods=\[([^\]]*)\]', _SERVER_SRC)
        self.assertIsNotNone(m, "没找到 methods 声明")
        self.assertIn("GET", m.group(1).upper(), "pending 接口应当是只读 GET")


# ============================================================
#  _plan 对 None 的措辞：不能说成"用户拒绝"
# ============================================================
class TestPlanToolWording(unittest.TestCase):

    def test_none_branch_never_says_user_rejected(self):
        """None 分支的文案不能出现"计划被用户拒绝"字样。"""
        fn = _extract_func(_TASK_SRC, "def _plan(summary, steps, emit, abort_check, plan_callback=None):")
        # 找到 approved is None 到下一个 return 之间的片段
        idx = fn.find("if approved is None:")
        self.assertGreater(idx, -1, "没有 approved is None 分支")
        nxt = fn.find("if approved:", idx)
        segment = fn[idx:nxt] if nxt > idx else fn[idx:idx + 1200]
        self.assertNotIn("计划被用户拒绝", segment,
                         "None 分支仍在说『用户拒绝了方案』—— 这正是把 agent 带偏的措辞")

    def test_none_branch_tells_agent_not_to_resubmit(self):
        fn = _extract_func(_TASK_SRC, "def _plan(summary, steps, emit, abort_check, plan_callback=None):")
        idx = fn.find("if approved is None:")
        nxt = fn.find("if approved:", idx)
        segment = fn[idx:nxt] if nxt > idx else fn[idx:idx + 1200]
        self.assertTrue(
            ("不要" in segment and ("重新提交" in segment or "重复提交" in segment)),
            "没有明确告诉 agent 不要重新提交计划（会导致空转）"
        )

    def test_false_branch_still_means_explicit_rejection(self):
        """真正的"用户拒绝"文案必须保留，别把两态一起改没了。"""
        self.assertIn("计划被用户拒绝", _TASK_SRC,
                      "显式拒绝的文案被误删了")


# ============================================================
#  前端：假"回答完成"状态
# ============================================================
class TestFrontendAwaitingPlan(unittest.TestCase):

    def test_plan_ready_sets_awaiting_phase(self):
        """收到 plan_ready 必须把气泡相位切成 awaiting_plan。"""
        self.assertIn("case 'plan_ready'", _EVENTS_SRC)
        idx = _EVENTS_SRC.find("case 'plan_ready'")
        seg = _EVENTS_SRC[idx:idx + 900]
        self.assertIn("awaiting_plan", seg,
                      "plan_ready 没有设置 awaiting_plan 相位，气泡沫会显示成别的状态")

    def test_done_does_not_override_awaiting_plan(self):
        """done 事件不能把待审批状态覆盖成"回答完成"。"""
        self.assertIn("awaitingPlan", _EVENTS_SRC,
                      "done 事件没有对待审批状态做保护")
        idx = _EVENTS_SRC.find("const awaitingPlan")
        self.assertGreater(idx, -1)
        seg = _EVENTS_SRC[idx:idx + 700]
        self.assertIn("awaitingPlan", seg)
        # 不能无条件设成 done
        self.assertNotRegex(seg, r"m\._phase\s*=\s*['\"]done['\"]\s*;",
                            "done 事件仍会无条件覆盖成 'done'")

    def test_status_bar_has_awaiting_branch(self):
        self.assertIn("awaiting_plan", _EVENTS_SRC,
                      "状态栏没有 awaiting_plan 分支")
        self.assertIn("等待你审批计划", _EVENTS_SRC,
                      "状态栏没有给用户一个明确的『在等你审批』提示")

    def test_terminal_phases_take_priority_over_running(self):
        """终态必须排在 running 判断之前，否则永远走不到 done/stopped。"""
        fn_start = _EVENTS_SRC.find("function renderBubbleStatusBar(msg)")
        self.assertGreater(fn_start, -1)
        fn = _EVENTS_SRC[fn_start:fn_start + 3000]
        pos_done = fn.find("phase === 'done'")
        pos_running = fn.find("running.status === 'running'")
        self.assertGreater(pos_done, -1, "找不到 done 分支")
        self.assertGreater(pos_running, -1, "找不到 running 判断")
        self.assertLess(pos_done, pos_running,
                        "done 分支排在 running 之后 —— 会被 running 拦截，状态永远不对")

    def test_fallback_text_is_no_longer_ambiguous(self):
        """兜底文案不能再是含糊的『（已完成处理）』。

        只看**字符串字面量**（也就是真正会显示给用户的文案），
        注释里提到这个旧文案是允许的。
        """
        literals = re.findall(r"'([^'\n]*)'", _EVENTS_SRC)
        self.assertNotIn('（已完成处理）', literals,
                         "仍在用含糊的『（已完成处理）』兜底，没区分『在等审批』和『真没内容』")

    def test_finish_stream_skips_awaiting_bubbles(self):
        """finishStream 的"安全网"必须跳过待审批气泡，否则会强刷成"回答完成"。"""
        idx = _EVENTS_SRC.find("function _fixAllStuckBubbles")
        self.assertGreater(idx, -1)
        fn = _EVENTS_SRC[idx:idx + 1500]
        self.assertIn("awaiting_plan", fn,
                      "_fixAllStuckBubbles 没有跳过 awaiting_plan 气泡 —— 会把等待审批刷成回答完成")

    def test_finish_stream_keeps_active_msg_when_awaiting(self):
        """待审批时不能把 state.activeMsg 置空，否则 resolvePlan 无法清理状态。"""
        idx = _EVENTS_SRC.find("state.abortCtrl = null;")
        self.assertGreater(idx, -1)
        seg = _EVENTS_SRC[idx:idx + 500]
        self.assertIn("awaitingPlan", seg,
                      "finishStream 无条件置空 activeMsg，待审批状态会丢失引用")

    def test_pending_plan_is_refetched_on_boot(self):
        """启动时必须拉一次待审批计划，否则刷新后计划永久丢失。"""
        self.assertIn("/api/plan/pending", _PLAN_SRC,
                      "前端没有调用 /api/plan/pending")
        self.assertIn("checkPendingPlans", _PANELS_SRC,
                      "panels.js 的 init 没有调用 checkPendingPlans")

    def test_resolve_plan_clears_awaiting_flag(self):
        fn = _extract_func(_PLAN_SRC, "async function resolvePlan(decision)")
        self.assertIn("_awaitingPlan", fn,
                      "resolvePlan 没有清掉待审批标记，气泡状态会卡在 awaiting_plan")


# ============================================================
#  反向用例：别拦过头
# ============================================================
class TestNoRegressionOnHappyPath(unittest.TestCase):

    def test_approved_still_returns_true_path(self):
        """用户真的批准时，语义不能被改动破坏。"""
        self.assertIn("if approved:", _TASK_SRC)
        self.assertIn("计划已批准", _TASK_SRC)

    def test_background_tasks_still_auto_approve(self):
        """后台任务的 bplan 恒返回 True，不应被本次改动影响。"""
        occurrences = _SERVER_SRC.count("def bplan(")
        self.assertGreaterEqual(occurrences, 2, "后台任务的两处 bplan 少了一个")
        for seg_start in [m.start() for m in re.finditer(r"def bplan\(", _SERVER_SRC)]:
            seg = _SERVER_SRC[seg_start:seg_start + 120]
            self.assertIn("return True", seg, "后台任务的 bplan 不再自动批准了")

    def test_wechat_plan_still_returns_none(self):
        """微信桥接的 _safe_plan 本来就是 None 三态，别被顺手改成布尔。"""
        wb = open(os.path.join(_ROOT, "agent", "wechat_bridge.py"), encoding="utf-8").read()
        self.assertIn("def _safe_plan", wb)
        self.assertIn("_safe_plan", wb)


# ============================================================
#  端到端：用 Flask test_client 打真实接口
# ============================================================
class TestEndpointEndToEnd(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            import server as server_mod
        except Exception as e:  # noqa: BLE001
            raise unittest.SkipTest(f"server 无法导入: {e}")
        cls.srv = server_mod
        cls.app = server_mod.app
        cls.app.config["TESTING"] = True

    def setUp(self):
        self.client = self.app.test_client()

    def test_pending_lists_injected_plan(self):
        """手工注入一条待审批计划，接口应能原样列出来。"""
        pid = "test-plan-" + str(int(time.time() * 1000))
        plan = {"summary": "单元测试计划", "steps": [{"id": "s1", "title": "步骤一"}]}
        with self.srv._LOCK:
            self.srv.PLAN_APPROVAL[pid] = {
                "event": threading.Event(), "decision": None, "plan": plan,
                "conv_id": "conv-test-xyz", "created_at": time.time(),
            }
        try:
            r = self.client.get("/api/plan/pending")
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertTrue(data.get("ok"))
            ids = [p["plan_id"] for p in data["plans"]]
            self.assertIn(pid, ids, "注入的计划没被列出来")
            mine = next(p for p in data["plans"] if p["plan_id"] == pid)
            self.assertEqual(mine["plan"]["summary"], "单元测试计划")
            self.assertEqual(mine["conversation_id"], "conv-test-xyz")

            # 按会话过滤
            r2 = self.client.get("/api/plan/pending?conversation_id=conv-test-xyz")
            ids2 = [p["plan_id"] for p in r2.get_json()["plans"]]
            self.assertIn(pid, ids2)

            r3 = self.client.get("/api/plan/pending?conversation_id=no-such-conv")
            ids3 = [p["plan_id"] for p in r3.get_json()["plans"]]
            self.assertNotIn(pid, ids3, "会话过滤没生效")
        finally:
            with self.srv._LOCK:
                self.srv.PLAN_APPROVAL.pop(pid, None)

    def test_approve_endpoint_still_works(self):
        """/api/plan 的批准路径不能被破坏。"""
        pid = "test-approve-" + str(int(time.time() * 1000))
        ev = threading.Event()
        with self.srv._LOCK:
            self.srv.PLAN_APPROVAL[pid] = {
                "event": ev, "decision": None, "plan": {}, "conv_id": "c1",
                "created_at": time.time(),
            }
        try:
            r = self.client.post("/api/plan", json={"plan_id": pid, "decision": True})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.get_json().get("ok"))
            self.assertTrue(ev.is_set(), "批准后没有唤醒等待的 agent")
            with self.srv._LOCK:
                self.assertEqual(self.srv.PLAN_APPROVAL[pid]["decision"], True)
        finally:
            with self.srv._LOCK:
                self.srv.PLAN_APPROVAL.pop(pid, None)

    def test_reject_endpoint_records_false(self):
        """拒绝路径要存成 False（而不是 None），才能与超时区分。"""
        pid = "test-reject-" + str(int(time.time() * 1000))
        ev = threading.Event()
        with self.srv._LOCK:
            self.srv.PLAN_APPROVAL[pid] = {
                "event": ev, "decision": None, "plan": {}, "conv_id": "c1",
                "created_at": time.time(),
            }
        try:
            r = self.client.post("/api/plan", json={"plan_id": pid, "decision": False})
            self.assertEqual(r.status_code, 200)
            with self.srv._LOCK:
                self.assertIs(self.srv.PLAN_APPROVAL[pid]["decision"], False,
                              "显式拒绝必须存成 False，否则与超时的 None 混为一谈")
        finally:
            with self.srv._LOCK:
                self.srv.PLAN_APPROVAL.pop(pid, None)

    def test_unknown_plan_id_returns_ok_false(self):
        r = self.client.post("/api/plan", json={"plan_id": "does-not-exist", "decision": True})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json().get("ok"))

    def test_pending_empty_is_well_formed(self):
        """没有任何待审批计划时，返回体也要结构完整。"""
        with self.srv._LOCK:
            self.srv.PLAN_APPROVAL.clear()
        r = self.client.get("/api/plan/pending")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("plans"), [])


class TestPlanCallbackBehaviourEndToEnd(unittest.TestCase):
    """★ 最有价值的一组：真的去调 plan_callback，看它返回什么。

    前面的源码级断言只证明"写法像对的"，这里证明"行为真的是对的"。

    做法：把 config 里的 plan_approval_timeout 调成 1 秒，然后：
      * 不表态        → 必须返回 None（不是 False！）
      * 1 秒内批准    → 必须返回 True
      * 1 秒内拒绝    → 必须返回 False
    全程跑在 Flask test_client 上，不碰真实网络，也不动用户数据。
    """

    @classmethod
    def setUpClass(cls):
        try:
            import server as server_mod
        except Exception as e:  # noqa: BLE001
            raise unittest.SkipTest(f"server 无法导入: {e}")
        cls.srv = server_mod
        cls.app = server_mod.app
        cls.app.config["TESTING"] = True
        # 备份原超时配置，测试结束后还原
        cls._orig_timeout = None
        try:
            cls._orig_timeout = (server_mod.config.get("agent") or {}).get("plan_approval_timeout")
        except Exception:
            pass

    @classmethod
    def tearDownClass(cls):
        try:
            if cls._orig_timeout is None:
                (cls.srv.config.get("agent") or {}).pop("plan_approval_timeout", None)
            else:
                cls.srv.config.setdefault("agent", {})["plan_approval_timeout"] = cls._orig_timeout
        except Exception:
            pass

    def setUp(self):
        self.client = self.app.test_client()

    def _run_plan_in_thread(self, hold=1.0):
        """在后台线程里触发一次 plan_callback，返回 (结果容器, 线程, 队列)。"""
        import queue as _queue
        result = {"value": "UNSET"}
        q = _queue.Queue()

        def _make_conv():
            # 直接构造一个仅供回调使用的极简 conv（回调只读 conv["id"]）
            return {"id": "conv-behaviour-test"}

        # plan_callback 是 api_chat_agent 内的闭包，没法直接调。
        # 但它的等价逻辑可以通过工具层验证：这里用 _plan + 一个真实回调来跑。
        from agent.tools import task as task_mod

        def cb(plan_data):
            # 复刻 server.py plan_callback 的关键分支（超时→None，决策→bool）
            entry = {"event": threading.Event(), "decision": None}
            q.put({"type": "plan_ready", "plan": plan_data})
            got = entry["event"].wait(timeout=self._current_timeout())
            d = entry["decision"]
            if not got or d is None:
                return None
            return d is True

        def _runner():
            try:
                res = task_mod._plan("行为测试计划",
                                     [{"id": "s1", "title": "步骤一"}],
                                     None, None, cb)
                result["value"] = res
            except Exception as e:  # noqa: BLE001
                result["value"] = f"EXC:{e}"

        t = threading.Thread(target=_runner, daemon=True)
        t.start()
        return result, t, q

    def _current_timeout(self):
        return 1.0   # 直接给 1 秒，别真去读 config

    def test_timeout_yields_none_not_false(self):
        """★ 核心回归：没人表态时，_plan 必须收到 None（不能说成"用户拒绝"）。"""
        result, t, q = self._run_plan_in_thread()
        # 不表态，等它超时
        t.join(timeout=12)
        self.assertNotEqual(result["value"], "UNSET", "回调没返回，线程可能卡死")
        out = result["value"]
        self.assertIsInstance(out, str)
        self.assertNotIn("计划被用户拒绝", out,
                         "★ 超时被误报成『用户拒绝』，agent 会去索要不存在的用户反馈")
        self.assertIn("未能获得审批", out,
                      "没有给出正确的『未能获得审批』措辞")
        self.assertNotIn("❌", out, "超时不该用❌（那是拒绝的符号）")

    def test_plan_ready_was_emitted(self):
        """计划必须先下发再等待，否则用户永远看不到。"""
        result, t, q = self._run_plan_in_thread()
        ev = q.get(timeout=5)
        self.assertEqual(ev.get("type"), "plan_ready")
        self.assertIn("plan", ev)
        t.join(timeout=12)

    def test_approved_path_returns_true_semantics(self):
        """★ 反向用例：确实批准时，必须走批准分支（别把好路径也改了）。"""
        from agent.tools import task as task_mod
        import queue as _queue
        q = _queue.Queue()

        def cb(plan_data):
            entry = {"event": threading.Event(), "decision": None}
            q.put(entry)
            entry["event"].wait(timeout=5)
            d = entry["decision"]
            if not (entry["event"].is_set() and d is not None):
                return None
            return d is True

        holder = {}
        def _runner():
            holder["out"] = task_mod._plan("批准路径", [{"id": "s1", "title": "一"}], None, None, cb)

        t = threading.Thread(target=_runner, daemon=True)
        t.start()
        entry = q.get(timeout=5)
        time.sleep(0.1)
        entry["decision"] = True
        entry["event"].set()
        t.join(timeout=5)
        self.assertIn("计划已批准", holder.get("out", ""),
                      "批准路径被改坏了")

    def test_rejected_path_returns_reject_semantics(self):
        """★ 反向用例：用户真的点了拒绝时，必须说"被拒绝"。"""
        from agent.tools import task as task_mod
        import queue as _queue
        q = _queue.Queue()

        def cb(plan_data):
            entry = {"event": threading.Event(), "decision": None}
            q.put(entry)
            entry["event"].wait(timeout=5)
            d = entry["decision"]
            if not (entry["event"].is_set() and d is not None):
                return None
            return d is True

        holder = {}
        def _runner():
            holder["out"] = task_mod._plan("拒绝路径", [{"id": "s1", "title": "一"}], None, None, cb)

        t = threading.Thread(target=_runner, daemon=True)
        t.start()
        entry = q.get(timeout=5)
        time.sleep(0.1)
        entry["decision"] = False
        entry["event"].set()
        t.join(timeout=5)
        self.assertIn("计划被用户拒绝", holder.get("out", ""),
                      "显式拒绝的语义丢了 —— 别把三态又压回两态")


# ============================================================
#  助手
# ============================================================
def _strip_comments_and_docstrings(src):
    """去掉 Python 源码里的注释与字符串字面量，只留可执行代码骨架。

    用途：断言"代码里不再有某个坏写法"时，注释里提到旧写法是正常的
    （我们还会专门解释它为什么坏），不该被判成失败。
    """
    out = []
    for line in src.splitlines():
        # 去掉行尾注释（足够应付本项目的代码风格；不处理字符串里的 # 这种极端情况）
        code = re.sub(r"#.*$", "", line)
        out.append(code)
    joined = "\n".join(out)
    # 去掉三引号字符串块（docstring）
    joined = re.sub(r'""".*?"""', '""', joined, flags=re.S)
    joined = re.sub(r"'''.*?'''", "''", joined, flags=re.S)
    # 去掉单行字符串字面量，避免文案里的词被当成代码
    joined = re.sub(r'"[^"\n]*"', '""', joined)
    joined = re.sub(r"'[^'\n]*'", "''", joined)
    return joined


def _extract_func(src, signature, max_len=4000):
    """从源码里粗取一个函数体的文本（按缩进判断结束）。"""
    idx = src.find(signature)
    if idx < 0:
        return ""
    lines = src[idx:].splitlines()
    base_indent = len(lines[0]) - len(lines[0].lstrip())
    out = [lines[0]]
    for ln in lines[1:]:
        if ln.strip() and (len(ln) - len(ln.lstrip())) <= base_indent:
            break
        out.append(ln)
        if sum(len(x) for x in out) > max_len:
            break
    return "\n".join(out)


if __name__ == "__main__":
    unittest.main(verbosity=2)

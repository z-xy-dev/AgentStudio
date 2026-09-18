"""微信桥接层离线单元测试（不连任何真实微信、不连大模型）。

验证：
1. 白名单用户 -> agent 被调用，回复按 done 事件正确回写
2. 非白名单用户 -> agent 不被调用，且收到"无权限"提示
3. 长消息切分
4. 消息去重
"""
import atexit
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.wechat_session import WeChatSessionManager
from agent.wechat_backend import MockBackend
from agent.wechat_bridge import WeChatBridge

# 测试用的沙盒根目录。
# 刻意不用系统默认临时目录：Windows 上它落在 %LOCALAPPDATA%\Temp，而本模块要验证
# "敏感目录能被拦下"，测试自己的工作目录必须在一个**明确安全**的位置，否则会与
# 黑名单语义纠缠（实测：黑名单一度覆盖整个 ~\AppData，导致所有"应放行"用例被误拦）。
#
# ★ 清理性能（2026-09-19 实测修复）：
#   本机 `C:\Users\ZXY\Desktop\` 下的**目录删除**固定要 ~0.4~0.9 秒/次
#   （对比系统 temp 里是 0.008 秒）—— 桌面目录被实时监控（OneDrive / 杀软索引），
#   每次 unlink/rmdir 都要过一道拦截。**慢的是 syscall 次数，不是文件数**：
#     一次 rmtree 删「含 20 个子目录的父目录」= 0.53s
#     分 20 次 rmtree 删 20 个独立目录    = 7.9s（每次 0.395s）
#   旧实现逐个删 47 个沙盒目录 → 清理环节白烧 18.85 秒（占该脚本总时长 73%）。
#   现在改成：**本次运行只建一个「运行容器目录」，所有沙盒都塞在它下面，
#   退出时一次 rmtree 掉容器** —— 47 次删除降为 1 次。
#
# ⚠️ 清理仍要**留余地**：宿主有"单回合批量删除额度"，一键回归里几十个脚本同时在删
# 临时文件，很容易把额度用完 → 报 SAFE_DELETE_BULK_CONFIRM_REQUIRED。
# 改成一次删容器后，单脚本只消耗 1 次删除额度，反而更安全。
_SANDBOX_ROOT = None        # 所有运行容器都放在这里（项目内，测试目录下）
_RUN_CONTAINER = None       # 本次运行专属容器；退出时一次删掉它
_CONTAINER_CREATED = False
_STALE_AGE_SEC = 120        # 超过这个年龄的历史容器视为"上轮遗留"，顺手回收


def _reap_stale_containers(base):
    """回收上一次遗留下来的容器目录。

    为什么需要：一键回归用 `capture_output` 抓子进程输出，退出阶段的 atexit
    不一定能跑完（管道先关），于是容器会残留。本机桌面路径下每个目录删除要
    ~0.4s，残留累积会让后续运行越来越慢。

    安全性：**只删"名字像容器 + 年龄超过 _STALE_AGE_SEC"的**，绝不碰当前进程
    刚建的、也不碰目录里的其他东西。
    """
    try:
        names = os.listdir(base)
    except OSError:
        return
    now = time.time()
    for n in names:
        if not n.startswith("run_"):
            continue
        p = os.path.join(base, n)
        if not os.path.isdir(p):
            continue
        try:
            parts = n.split("_")
            if len(parts) < 3:
                continue
            if int(parts[2]) > now - _STALE_AGE_SEC:   # 太新，可能是并发的兄弟进程在用
                continue
            shutil.rmtree(p, ignore_errors=True)
        except (ValueError, OSError):
            continue


def _sandbox():
    """返回一个位于项目内的安全临时目录（不落在 AppData 下）。"""
    global _SANDBOX_ROOT, _RUN_CONTAINER, _CONTAINER_CREATED
    if _RUN_CONTAINER is None:
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_wechat")
        os.makedirs(base, exist_ok=True)
        _SANDBOX_ROOT = base
        _reap_stale_containers(base)
        # 容器名带时间戳，避免并发跑同一脚本时互相踩到
        _RUN_CONTAINER = os.path.join(base, "run_%d_%d" % (os.getpid(), int(time.time())))
        os.makedirs(_RUN_CONTAINER, exist_ok=True)
        atexit.register(_cleanup_sandbox)
        _CONTAINER_CREATED = True
    return tempfile.mkdtemp(dir=_RUN_CONTAINER)


def _cleanup_sandbox():
    """一次删掉本次运行的容器目录（失败不影响测试结果，也只消耗 1 次删除额度）。"""
    global _RUN_CONTAINER
    if not _CONTAINER_CREATED or not _RUN_CONTAINER:
        return
    shutil.rmtree(_RUN_CONTAINER, ignore_errors=True)
    _RUN_CONTAINER = None


def fake_run_agent(new_user, history, project_dir, config, emit,
                   permission_callback, abort_check=None, conv_id="", plan_callback=None):
    emit({"type": "text", "text": "你好"})
    emit({"type": "text", "text": "，我是 agent。"})
    emit({"type": "done", "text": "你好，我是 agent。收到：" + new_user["content"]})


def test_owner_flow():
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    convs = {}

    def create_conv(pd, text):
        cid = "conv_" + str(len(convs))
        convs[cid] = {"id": cid, "messages": []}
        return convs[cid]

    def load_conv(cid):
        return convs.get(cid)

    bridge = WeChatBridge(
        backend, sess, create_conv, load_conv,
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    backend.start()
    backend.inject("owner", "帮我写个脚本")
    time.sleep(0.3)

    assert any("收到：帮我写个脚本" in t for _, t in backend.sent), backend.sent
    # 同用户第二轮应复用同一会话
    assert sess.get_conv("mock:owner") == "conv_0"
    print("PASS owner_flow")


def test_nonowner_blocked():
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    calls = []

    def create_conv(pd, text):
        calls.append(text)
        return {"id": "x", "messages": []}

    def load_conv(cid):
        return None

    bridge = WeChatBridge(
        backend, sess, create_conv, load_conv,
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    backend.inject("stranger", "干坏事")
    time.sleep(0.2)

    assert len(calls) == 0, "非白名单不应触发 agent"
    assert any("没有权限" in t for _, t in backend.sent), backend.sent
    print("PASS nonowner_blocked")


def test_split():
    chunks = WeChatSessionManager.split_long("x" * 5000, limit=1800)
    assert len(chunks) == 3 and all(len(c) <= 1800 for c in chunks), chunks
    print("PASS split")


def test_dedup():
    sess = WeChatSessionManager(_sandbox())
    assert sess.dedup("m1") is True
    assert sess.dedup("m1") is False
    print("PASS dedup")


def test_rate_limit():
    sess = WeChatSessionManager(_sandbox())
    key = "mock:a"
    for _ in range(10):
        assert sess.rate_ok(key, max_per_min=10) is True
    assert sess.rate_ok(key, max_per_min=10) is False
    print("PASS rate_limit")


def test_result_is_persisted():
    """微信侧跑完的内容必须写回会话文件。

    这是 2026-09-16 用户实际反馈的 bug：手机上跟机器人聊完，本机 UI 里
    会话只有标题、messages 全空 —— 看起来"像另一个进程"，实际是产出没落盘。
    """
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {}

    def create_conv(pd, text):
        store["c1"] = {"id": "c1", "messages": [], "project_dir": pd}
        return store["c1"]

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "text", "text": "好的"})
        emit({"type": "done", "text": "好的，已完成。"})
        return [
            {"role": "user", "content": new_user["content"]},
            {"role": "assistant", "content": "好的，已完成。"},
        ]

    saved = []

    def save_conv(conv):
        saved.append(conv)
        store[conv["id"]] = conv

    bridge = WeChatBridge(
        backend, sess, create_conv, lambda cid: store.get(cid),
        save_conv=save_conv,
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    backend.inject("owner", "看下桌面有什么文件")
    time.sleep(0.4)

    assert saved, "必须调用 save_conv 落盘"
    conv = store["c1"]
    assert len(conv["messages"]) == 2, conv
    assert conv["messages"][0]["role"] == "user"
    assert conv["messages"][1]["role"] == "assistant"
    assert conv["via"] == "wechat", "应打上 wechat 来源标记"
    assert conv["messages"][0].get("timestamp"), "消息应带 timestamp"
    print("PASS result_is_persisted")


def test_persist_appends_not_overwrites():
    """并发场景：落盘必须以磁盘最新内容为底追加，不能覆盖已有消息。"""
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [{"role": "assistant", "content": "历史消息"}],
                    "project_dir": d}}

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "done", "text": "新回复"})
        return [{"role": "user", "content": new_user["content"]},
                {"role": "assistant", "content": "新回复"}]

    def save_conv(conv):
        store[conv["id"]] = conv

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=save_conv,
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    backend.inject("owner", "再来一次")
    time.sleep(0.4)

    msgs = store["c1"]["messages"]
    assert len(msgs) == 3, msgs
    assert msgs[0]["content"] == "历史消息", "不得覆盖已有消息"
    print("PASS persist_appends_not_overwrites")


def test_denied_tool_is_recorded():
    """工具被闸门拦下时必须记账 —— 否则 UI 无法解释"为什么它没干活"。"""
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    seen = {}

    def probing_run_agent(new_user, history, project_dir, config, emit,
                          permission_callback, abort_check=None, conv_id="",
                          plan_callback=None):
        # 模拟 agent 请求执行一个破坏性工具
        seen["allowed"] = permission_callback("DeleteFile", {"path": "x"}, "删除文件不可恢复", True)
        emit({"type": "done", "text": "被拦了"})
        return [{"role": "assistant", "content": "被拦了"}]

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=lambda c: store.update({c["id"]: c}),
        config={"wechat": {"allow_tools": True}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=probing_run_agent,
    )
    backend.inject("owner", "删掉桌面文件")
    time.sleep(0.4)

    assert seen.get("allowed") is False, "破坏性操作即便开了 allow_tools 也不得放行"
    assert bridge.denials, "被拦下的工具必须记录"
    assert bridge.denials[-1]["tool"] == "DeleteFile"
    # 调用方给了具体原因就用它；没给才回落到默认文案
    assert bridge.denials[-1]["reason"] == "删除文件不可恢复", bridge.denials
    print("PASS denied_tool_is_recorded")


def test_no_save_conv_is_safe():
    """未提供 save_conv 时不能抛异常（向后兼容旧调用方）。"""
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    bridge = WeChatBridge(
        backend, sess, lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    backend.inject("owner", "你好")
    time.sleep(0.3)
    assert any("收到：你好" in t for _, t in backend.sent), backend.sent
    print("PASS no_save_conv_is_safe")


def test_phone_run_notifies_browser():
    """手机侧跑完必须主动推事件给浏览器，否则用户得手动刷新才看得见。

    2026-09-16 用户反馈："怎么还要我主动刷新才会显示对话啊"。
    根因：桥接只落盘、不推送。本测试锁住"必须推送且带会话 id"。
    """
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    events = []

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "done", "text": "桌面有 3 个文件。"})
        return [{"role": "assistant", "content": "桌面有 3 个文件。"}]

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=lambda c: store.update({c["id"]: c}),
        notify_fn=events.append,
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    backend.inject("owner", "看下桌面有什么文件")
    time.sleep(0.4)

    assert events, "手机侧跑完必须推送事件（否则要手动刷新）"
    ev = events[-1]
    assert ev.get("conversation_id") == "c1", ev
    assert ev.get("via") == "wechat", "应标明来自手机侧"
    assert "手机" in (ev.get("source") or ""), ev
    assert ev.get("summary"), "应带摘要供 toast 展示"
    print("PASS phone_run_notifies_browser")


def test_notify_after_persist():
    """推送必须发生在落盘之后 —— 否则前端收到通知去拉会话，读到的还是旧内容。"""
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    order = []

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "done", "text": "完成"})
        return [{"role": "assistant", "content": "完成"}]

    def save_conv(c):
        order.append("save")
        store[c["id"]] = c

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=save_conv,
        notify_fn=lambda ev: order.append("notify"),
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    backend.inject("owner", "干活")
    time.sleep(0.4)

    assert "save" in order and "notify" in order, order
    assert order.index("save") < order.index("notify"), "必须先落盘再通知：" + str(order)
    print("PASS notify_after_persist")


def test_safe_plan_returns_none_not_false():
    """_safe_plan 必须返回 None（通道无审批能力），不能返回 False（用户拒绝）。

    这两个语义完全不同：
      False = 用户看到了计划、点了拒绝 → agent 该"调整方案后重新提交"
      None  = 这个通道根本没弹窗     → agent 该"别再规划了，直接干活/提问"

    2026-09-16 用户实际踩到：手机上连发两次需求，agent 两次都收到"计划被用户
    拒绝"，于是以为是内容不满意，重做了一版更深的计划再提交、又被秒拒，白烧
    两轮 token。根因就是这里写死 return False，把"没渠道"报成了"用户拒绝"。
    """
    d = _sandbox()
    bridge = WeChatBridge(
        MockBackend(), WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    got = bridge._safe_plan({"summary": "新建 redis.css", "steps": [{"id": 1}, {"id": 2}]})
    assert got is None, "必须是 None 表示通道无审批能力，实际=%r" % (got,)
    assert got is not False, "返回 False 会被表述成'用户拒绝'，语义错误"
    print("PASS safe_plan_returns_none_not_false")


def test_safe_plan_records_denial_and_fires_hook():
    """计划未审批必须留痕：记一条 denial + 触发 on_plan_submitted 回调。

    否则手机上发生的事在电脑端完全无痕，用户只看到会话里一句莫名的"计划被拒"。
    """
    d = _sandbox()
    bridge = WeChatBridge(
        MockBackend(), WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    seen = []
    bridge.on_plan_submitted = seen.append
    plan = {"summary": "重构 CSS", "steps": [{"id": 1}]}
    bridge._safe_plan(plan)

    assert any(x.get("tool") == "Plan" for x in bridge.denials), bridge.denials
    assert seen == [plan], "应把原样计划交给回调，实际=%r" % (seen,)
    print("PASS safe_plan_records_denial_and_fires_hook")


def test_safe_plan_tolerates_bad_hook():
    """回调抛异常不能影响审批返回值（回调是 UI 侧的，不该把主流程带崩）。"""
    d = _sandbox()
    bridge = WeChatBridge(
        MockBackend(), WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )

    def boom(_):
        raise RuntimeError("UI 挂了")

    bridge.on_plan_submitted = boom
    assert bridge._safe_plan({"summary": "x", "steps": []}) is None
    print("PASS safe_plan_tolerates_bad_hook")


def test_reply_echoes_user_question():
    """手机回复的最前面必须带一句用户原话。

    2026-09-16 用户反馈："怎么看不到我的提问，只有回答" —— 微信里 AI 的回答被
    拆成多条长消息发出，往上翻几屏就分不清在答哪一句了。
    """
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "done", "text": "这是很长的回答正文。"})
        return [{"role": "assistant", "content": "这是很长的回答正文。"}]

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=lambda c: store.update({c["id"]: c}),
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    backend.inject("owner", "给我讲讲 redis 缓存")
    time.sleep(0.4)

    joined = "\n".join(t for (_u, t) in backend.sent)
    assert "给我讲讲 redis 缓存" in joined, "回复里必须回显用户提问：%r" % (joined,)
    assert "这是很长的回答正文。" in joined, joined
    # 回显必须在正文之前
    assert joined.index("给我讲讲 redis 缓存") < joined.index("这是很长的回答正文。"), \
        "回显应置于回答之前"
    print("PASS reply_echoes_user_question")


def test_reply_echo_truncates_long_question():
    """超长提问要截断，不能把一整段原文原样贴回（浪费手机屏幕）。"""
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "done", "text": "好。"})
        return [{"role": "assistant", "content": "好。"}]

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=lambda c: store.update({c["id"]: c}),
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    long_q = "请帮我改一下" + ("非常长的需求描述" * 40)
    backend.inject("owner", long_q)
    time.sleep(0.4)

    joined = "\n".join(t for (_u, t) in backend.sent)
    assert "…" in joined, "超长提问应带省略号：%r" % (joined[:300],)
    assert long_q not in joined, "不应把超长原文整段贴回"
    # 引用行本身应控制在合理长度
    first = backend.sent[0][1].split("\n")[0]
    assert len(first) <= 80, "引用行过长：%d 字" % len(first)
    print("PASS reply_echo_truncates_long_question")


def test_progress_text_translates_tools():
    """工具事件要翻译成人话，且带上步数与目标文件名。"""
    d = _sandbox()
    bridge = WeChatBridge(
        MockBackend(), WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    st = {}
    a = bridge._progress_text(
        {"type": "tool", "name": "Read", "status": "running",
         "input": {"path": r"C:\proj\src\App.tsx"}}, st)
    assert a and "读取文件" in a and "App.tsx" in a and "第 1 步" in a, a
    b = bridge._progress_text(
        {"type": "tool", "name": "Write", "status": "running",
         "input": {"path": r"C:\proj\src\New.tsx"}}, st)
    assert "第 2 步" in b, b
    assert bridge._progress_text({"type": "tool", "name": "Bash", "status": "done"}, st) is None
    assert "拦下" in bridge._progress_text(
        {"type": "tool", "name": "Bash", "status": "denied"}, st)
    assert "出错" in bridge._progress_text(
        {"type": "tool", "name": "Edit", "status": "error"}, st)
    print("PASS progress_text_translates_tools")


def test_progress_text_ignores_noise():
    """记账类事件（usage/turn_usage/thinking）不该播报，否则刷屏。"""
    d = _sandbox()
    bridge = WeChatBridge(
        MockBackend(), WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    st = {}
    for t in ("usage", "turn_usage", "thinking", "checkpoint_created", "narr_break"):
        assert bridge._progress_text({"type": t, "text": "x"}, st) is None, t
    print("PASS progress_text_ignores_noise")


def test_progress_is_throttled():
    """进度必须节流：短时间内的连续事件只发第一条。"""
    d = _sandbox()
    backend = MockBackend()
    bridge = WeChatBridge(
        backend, WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    st = {}
    send = bridge._progress_sender("owner", st)
    send("第一条")
    send("第二条")     # 太密，应被丢
    send("第三条")     # 同上
    got = [t for (_u, t) in backend.sent]
    assert got == ["第一条"], got
    # 把该类的时间戳推回过去，应能继续发
    st["notice_ts"] = 0
    send("第四条")
    assert [t for (_u, t) in backend.sent][-1] == "第四条"
    print("PASS progress_is_throttled")


def test_progress_tool_slot_is_independent():
    """工具类与通知类各有独立的节流槽：招呼语不能挤掉第一个工具进度。

    2026-09-16 实测踩到：开头 psend("收到") 占用全局计数后，紧随其后的
    第一个工具事件被判定为"太密"丢弃，用户看到的仍是"回了个招呼又没动静"。
    """
    d = _sandbox()
    backend = MockBackend()
    bridge = WeChatBridge(
        backend, WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    st = {}
    send = bridge._progress_sender("owner", st)
    send("🤖 收到，正在处理…", slot="hello")             # 招呼走独立槽
    send("🔧 读取文件：App.tsx（第 1 步）", important=True)  # 工具槽首条，必须发
    got = [t for (_u, t) in backend.sent]
    assert len(got) == 2, "工具首条被招呼语挤掉了：" + str(got)
    assert "读取文件" in got[1], got
    # 但同槽第二条在间隔内仍要挡
    send("🔧 写入文件：New.tsx（第 2 步）", important=True)
    assert len([t for (_u, t) in backend.sent]) == 2, backend.sent
    print("PASS progress_tool_slot_is_independent")


def test_progress_dedupes_same_text():
    """同样的文案不重复发（例如连续多个 notice 内容一致）。"""
    d = _sandbox()
    backend = MockBackend()
    bridge = WeChatBridge(
        backend, WeChatSessionManager(d),
        lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    st = {"notice_ts": 0}
    send = bridge._progress_sender("owner", st)
    send("同样的话")
    st["notice_ts"] = 0
    send("同样的话")
    assert len(backend.sent) == 1, backend.sent
    print("PASS progress_dedupes_same_text")


def test_progress_streams_to_phone():
    """端到端：agent 跑的过程中，手机侧应能收到进度消息。

    这是本次用户需求的核心 —— "不知道有没有卡"。
    """
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}

    def stored_run_agent(new_user, history, project_dir, config, emit,
                         permission_callback, abort_check=None, conv_id="",
                         plan_callback=None):
        emit({"type": "tool", "name": "Read", "status": "running",
              "input": {"path": r"C:\p\App.tsx"}})
        emit({"type": "usage", "model_id": "m", "usage": {}})
        emit({"type": "tool", "name": "Write", "status": "running",
              "input": {"path": r"C:\p\New.tsx"}})
        emit({"type": "done", "text": "写完了。"})
        return [{"role": "assistant", "content": "写完了。"}]

    bridge = WeChatBridge(
        backend, sess, lambda pd, t: store["c1"], lambda cid: store.get(cid),
        save_conv=lambda c: store.update({c["id"]: c}),
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=stored_run_agent,
    )
    backend.inject("owner", "改一下")
    time.sleep(0.5)

    joined = "\n".join(t for (_u, t) in backend.sent)
    assert "正在处理" in joined, "开头应立刻回应，别让用户干等：" + joined
    assert "读取文件" in joined, "工具进度应推给手机：" + joined
    assert "写完了" in joined, "最终结果仍要推送：" + joined
    print("PASS progress_streams_to_phone")


def test_no_notify_fn_is_safe():
    """未提供 notify_fn 时不能抛异常（向后兼容）。"""
    d = _sandbox()
    sess = WeChatSessionManager(d)
    backend = MockBackend()
    bridge = WeChatBridge(
        backend, sess, lambda pd, t: {"id": "c1", "messages": []},
        lambda cid: {"id": "c1", "messages": []},
        config={"wechat": {}}, project_dir=d,
        owner_allowlist=["mock:owner"], run_agent_fn=fake_run_agent,
    )
    backend.inject("owner", "你好")
    time.sleep(0.3)
    assert any("收到：你好" in t for _, t in backend.sent), backend.sent
    print("PASS no_notify_fn_is_safe")


# ═══════════════════════════════════════════════════════════════════
# 以下为 2026-09-16「手机侧放开破坏性操作 + /项目 切换」新增用例。
#
# 背景：用户要求"操控者也是我，放开操作权限"。微信里**没有确认弹窗**，
# 所以安全边界必须由代码守住，而不是靠用户记得别乱发。两组测试分别锁住：
#   ① open_destructive 开关的语义（开了放行 / 没开照拦）
#   ② 敏感目录黑名单永远是最后一道兜底（开了开关也不许碰系统关键位置）
#   ③ /项目 指令真能改会话目录，且真的传给了 run_agent
# ═══════════════════════════════════════════════════════════════════

def _mk_bridge(tmpdir, wcfg=None, run_agent_fn=None, store=None, saved=None):
    """搭一个最小可用的 bridge（无网络、无模型）。"""
    sess = WeChatSessionManager(tmpdir)
    backend = MockBackend()
    store = store if store is not None else {}
    if "c1" not in store:
        store["c1"] = {"id": "c1", "messages": [], "project_dir": tmpdir}

    def create_conv(pd, text):
        store["c1"]["project_dir"] = pd
        return store["c1"]

    def save_conv(conv):
        store[conv["id"]] = conv
        if saved is not None:
            saved.append(conv)

    bridge = WeChatBridge(
        backend, sess, create_conv, lambda cid: store.get(cid),
        save_conv=save_conv,
        config={"wechat": dict(wcfg or {})}, project_dir=tmpdir,
        owner_allowlist=["mock:owner"],
        run_agent_fn=run_agent_fn or fake_run_agent,
    )
    return bridge, backend, store


def test_open_destructive_allows_delete_file():
    """开了 open_destructive，破坏性工具（force=True）才放行。

    这是用户明确要的"给我操作权限"。非空转：把开关关掉必须变成拒绝。
    """
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(
        d, wcfg={"allow_tools": True, "open_destructive": True})

    assert bridge.open_destructive is True
    ok = bridge._safe_permission("DeleteFile", {"path": os.path.join(d, "a.txt")},
                                 "删除文件", True)
    assert ok is True, "开了 open_destructive 后删除文件应放行"
    assert bridge.denials == [], bridge.denials
    print("PASS open_destructive_allows_delete_file")


def test_destructive_denied_when_switch_off():
    """没开开关时，破坏性操作照旧被拦并记账（默认安全）。"""
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(d, wcfg={"allow_tools": True})

    assert bridge.open_destructive is False
    ok = bridge._safe_permission("DeleteFile", {"path": os.path.join(d, "a.txt")},
                                 "", True)
    assert ok is False, "未开开关时不得放行破坏性操作"
    assert bridge.denials and bridge.denials[-1]["tool"] == "DeleteFile"
    # 非破坏性工具在 allow_tools=True 时仍应放行，别再退回"全部拒绝"
    assert bridge._safe_permission("ReadFile", {"path": "x"}) is True
    print("PASS destructive_denied_when_switch_off")


def test_tools_denied_when_allow_tools_off():
    """allow_tools=False 是最外层总闸：什么工具都不放行。"""
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(
        d, wcfg={"allow_tools": False, "open_destructive": True})
    assert bridge._safe_permission("ReadFile", {"path": "x"}) is False
    assert bridge._safe_permission("DeleteFile", {"path": "x"}, "", True) is False
    print("PASS tools_denied_when_allow_tools_off")


def test_sensitive_dirs_block_even_when_open():
    """黑名单是最后兜底：开了 open_destructive 也不许碰系统关键位置。

    这是"只放开我一个人 + 敏感目录黑名单"里后半句的代码化。
    非空转：同一条命令把目标换成项目目录，必须变成放行（见下一个断言）。
    """
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(
        d, wcfg={"allow_tools": True, "open_destructive": True})

    appdata = os.path.expanduser("~\\AppData")
    cases = [
        (r"C:\Windows\System32\drivers\etc\hosts", "系统目录"),
        (r"C:\Windows", "系统根"),
        (r"C:\Program Files\something\x.txt", "Program Files"),
        ("C:/Program Files (x86)/a", "Program Files (x86)"),
        (r"C:\ProgramData\x", "ProgramData"),
        (os.path.join(appdata, "Roaming", "Microsoft", "Windows",
                      "Start Menu", "Programs", "Startup", "evil.exe"), "自启动目录"),
        # 本程序自己的配置：删了服务起不来，且没法从手机侧恢复
        (os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "config.json"), "程序自身配置"),
    ]
    for path, label in cases:
        ok = bridge._safe_permission("DeleteFile", {"path": path}, "", True)
        assert ok is False, "敏感路径必须拦下：%s (%s)" % (path, label)
    assert len(bridge.denials) == len(cases), bridge.denials
    assert all("敏感目录" in x["reason"] for x in bridge.denials), bridge.denials

    # 非空转对照：普通项目目录下的删除必须放行，证明上面的 False 不是"全都拒绝"
    ok = bridge._safe_permission(
        "DeleteFile", {"path": os.path.join(d, "junk.txt")}, "", True)
    assert ok is True, "项目目录下的删除应放行（否则黑名单等于把功能关死了）"
    print("PASS sensitive_dirs_block_even_when_open")


def test_sensitive_dirs_block_bash_command():
    """Bash 里出现敏感路径同样要被拦（不能只防 DeleteFile）。"""
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(
        d, wcfg={"allow_tools": True, "open_destructive": True})

    assert bridge._safe_permission(
        "Bash", {"command": "rm -rf C:/Windows/System32"}, "", True) is False
    assert bridge._safe_permission(
        "Bash", {"command": r"del /f /q C:\ProgramData\x"}, "", True) is False
    # 项目目录下的普通删除仍应放行（黑名单不能把正常干活也拦住）
    assert bridge._safe_permission(
        "Bash", {"command": "rm -rf " + os.path.join(d, "build")}, "", True) is True
    print("PASS sensitive_dirs_block_bash_command")


def test_sensitive_dirs_env_extra():
    """黑名单可用环境变量追加，方便用户自己加条目。"""
    import agent.wechat_bridge as wb
    extra = os.path.join(_sandbox(), "secret")
    old = os.environ.get(wb._SENSITIVE_DIR_ENV)
    os.environ[wb._SENSITIVE_DIR_ENV] = extra
    try:
        dirs = wb._default_sensitive_dirs()
        assert any(os.path.normcase(os.path.normpath(x)) ==
                   os.path.normcase(os.path.normpath(extra)) for x in dirs), dirs
    finally:
        if old is None:
            os.environ.pop(wb._SENSITIVE_DIR_ENV, None)
        else:
            os.environ[wb._SENSITIVE_DIR_ENV] = old
    print("PASS sensitive_dirs_env_extra")


def test_is_under_not_prefix_fooled():
    """按路径分量比较：`C:\\Program FilesX` 不该被当成 `C:\\Program Files` 的子路径。"""
    from agent.wechat_bridge import _is_under, _norm
    assert _is_under(r"C:\Windows\System32\a.txt", r"C:\Windows") is True
    assert _is_under(r"C:\Windows", r"C:\Windows") is True
    assert _is_under(r"C:\WindowsX\a.txt", r"C:\Windows") is False
    assert _is_under(r"C:\Other\Windows", r"C:\Windows") is False
    if os.name == "nt":
        assert _norm(r"C:\A\B\\") == _norm("c:/a/b"), "Windows 下应忽略大小写与分隔符"
    print("PASS is_under_not_prefix_fooled")


def test_blacklist_not_overbroad():
    """黑名单不能宽到把正常干活也拦了。

    踩过的坑：最初把整个 `~\\AppData` 拉黑，结果本机 tempfile 就落在
    `%LOCALAPPDATA%\\Temp`，所有"应该放行"的用例被连带拦死 —— 用户如果在
    AppData 下有正经项目，也会被莫名其妙挡住。这里锁住"只有自启动目录被拦"。
    """
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(
        d, wcfg={"allow_tools": True, "open_destructive": True})

    appdata = os.path.expanduser("~\\AppData")
    # AppData 下的普通路径（非自启动）应当放行
    assert bridge._safe_permission(
        "DeleteFile", {"path": os.path.join(appdata, "Local", "Temp", "x.tmp")},
        "", True) is True, "AppData 普通路径不应被拦（否则过宽）"
    assert bridge.denials == [], bridge.denials
    print("PASS blacklist_not_overbroad")


def test_project_cmd_lists_projects():
    """/项目（不带参数）应回复当前项目 + 带序号的可选列表，并标出当前项。"""
    d = _sandbox()
    p2 = _sandbox()
    # 把 d 放进列表，才能验证"当前项目被标出来"
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    bridge, backend, _s = _mk_bridge(d, wcfg={"projects": [d, p2]}, store=store)
    assert len(bridge.projects) == 2, bridge.projects

    backend.inject("owner", "/项目")
    time.sleep(0.2)

    txt = backend.sent[-1][1]
    assert "1." in txt and d in txt, txt
    assert "2." in txt and p2 in txt, txt
    assert "← 当前" in txt, "应标出当前项目：" + txt
    # 非空转：当前项标记必须挂在 1 号（d）那行，不能随便挂
    line1 = [ln for ln in txt.splitlines() if ln.strip().startswith("1.")][0]
    assert "← 当前" in line1, "当前项标记应挂在 d 所在行：" + txt
    print("PASS project_cmd_lists_projects")


def test_project_cmd_lists_empty_projects():
    """没配可选项目时，应引导用户直接用绝对路径，而不是回一句空白。"""
    d = _sandbox()
    bridge, backend, _s = _mk_bridge(d, wcfg={})
    assert bridge.projects == []

    backend.inject("owner", "/项目")
    time.sleep(0.2)

    txt = backend.sent[-1][1]
    assert "当前项目" in txt and d in txt, txt
    assert "没有预置可选项目" in txt, txt
    assert "/项目" in txt, "应给出用法提示：" + txt
    print("PASS project_cmd_lists_empty_projects")


def test_project_cmd_switch_by_index():
    """/项目 2 应把会话的 project_dir 改成第 2 个项目并落盘。"""
    d = _sandbox()
    p1, p2 = _sandbox(), _sandbox()
    saved = []
    calls = {}

    def probe(new_user, history, project_dir, config, emit,
              permission_callback, abort_check=None, conv_id="",
              plan_callback=None):
        calls["pd"] = project_dir
        emit({"type": "done", "text": "ok"})
        return []

    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    bridge, backend, _s = _mk_bridge(
        d, wcfg={"projects": [p1, p2]}, run_agent_fn=probe,
        store=store, saved=saved)

    backend.inject("owner", "/项目 2")
    time.sleep(0.2)
    assert store["c1"]["project_dir"] == p2, store["c1"]
    assert saved, "切换后必须落盘"
    assert "已切换项目" in backend.sent[-1][1], backend.sent

    # 关键一步：切完之后真干活，run_agent 必须收到新目录
    backend.inject("owner", "帮我看看目录")
    time.sleep(0.3)
    assert calls.get("pd") == p2, "run_agent 必须收到切换后的目录，实际 %r" % calls
    print("PASS project_cmd_switch_by_index")


def test_project_cmd_switch_by_path():
    """/项目 <绝对路径> 直接切到该目录。"""
    d = _sandbox()
    target = _sandbox()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    bridge, backend, _s = _mk_bridge(d, store=store)

    backend.inject("owner", "/项目 " + target)
    time.sleep(0.2)
    assert store["c1"]["project_dir"] == target, store["c1"]
    print("PASS project_cmd_switch_by_path")


def test_project_cmd_rejects_bad_input():
    """非法序号 / 不存在的目录 / 乱参数都要给明确错误，且不能改动当前项目。"""
    d = _sandbox()
    p1 = _sandbox()
    store = {"c1": {"id": "c1", "messages": [], "project_dir": d}}
    bridge, backend, _s = _mk_bridge(d, wcfg={"projects": [p1]}, store=store)

    backend.inject("owner", "/项目 99")
    time.sleep(0.15)
    assert "超出范围" in backend.sent[-1][1], backend.sent
    assert store["c1"]["project_dir"] == d, "非法输入不得改动项目"

    backend.inject("owner", "/项目 C:\\definitely_not_exist_zz_9182")
    time.sleep(0.15)
    assert "目录不存在" in backend.sent[-1][1], backend.sent
    assert store["c1"]["project_dir"] == d

    backend.inject("owner", "/项目 乱写的")
    time.sleep(0.15)
    assert "用法" in backend.sent[-1][1], backend.sent
    assert store["c1"]["project_dir"] == d
    print("PASS project_cmd_rejects_bad_input")


def test_project_cmd_not_swallowed_by_agent():
    """/项目 是被拦截的控制指令，绝不能发给 agent 白烧一轮 token。"""
    d = _sandbox()
    p1 = _sandbox()
    called = []

    def probe(*a, **kw):
        called.append(1)

    bridge, backend, _s = _mk_bridge(
        d, wcfg={"projects": [p1]}, run_agent_fn=probe)

    backend.inject("owner", "/项目")
    time.sleep(0.2)
    assert called == [], "/项目 不应进入 agent"
    assert any("/项目" in t or "当前项目" in t for _, t in backend.sent), backend.sent
    print("PASS project_cmd_not_swallowed_by_agent")


def test_conv_project_dir_falls_back_when_missing():
    """会话里记的目录已被删掉时，回退到默认目录 —— 不能让 agent 在不存在的地方干活。"""
    d = _sandbox()
    bridge, _b, _s = _mk_bridge(d)
    assert bridge._conv_project_dir({"project_dir": r"C:\no_such_dir_zz_11"}) == d
    assert bridge._conv_project_dir({}) == d
    assert bridge._conv_project_dir(None) == d
    other = _sandbox()
    assert bridge._conv_project_dir({"project_dir": other}) == other
    print("PASS conv_project_dir_falls_back_when_missing")


def test_as_bool_strict():
    """`bool("false")` 是 True —— 这个开关必须严格解析，否则会朝危险方向误判。

    配置文件是用户手改的，`"open_destructive": "false"`（带引号）是常见笔误；
    若当成 True，就等于**悄悄放开了删文件权限**，且后果不可逆。
    """
    from agent.wechat_bridge import _as_bool
    for v in (True, "true", "True", " TRUE ", "1", 1, "yes", "on", "y"):
        assert _as_bool(v) is True, "应判为真：%r" % (v,)
    for v in (False, "false", "False", "0", 0, "", "no", "off", None, [], {}, "乱七八糟"):
        assert _as_bool(v) is False, "应判为假：%r" % (v,)
    print("PASS as_bool_strict")


def test_load_projects_filters_bad_entries():
    """projects 配置里混入不存在的目录/空串/非字符串时要被过滤掉。"""
    d = _sandbox()
    p1 = _sandbox()
    bridge, _b, _s = _mk_bridge(d, wcfg={"projects": [
        p1, p1,                      # 重复项只留一个
        "", "   ", None, 123,        # 无效项
        r"C:\no_such_dir_zz_22",     # 不存在
    ]})
    assert bridge.projects == [p1], bridge.projects
    print("PASS load_projects_filters_bad_entries")


def test_status_exposes_new_fields():
    """设置页要靠 status() 显示开关状态，字段不能漏。"""
    d = _sandbox()
    p1 = _sandbox()
    bridge, _b, _s = _mk_bridge(
        d, wcfg={"allow_tools": True, "open_destructive": True, "projects": [p1]})
    st = bridge.status()
    assert st["open_destructive"] is True, st
    assert st["projects"] == [p1], st
    assert st["default_project_dir"] == d, st
    print("PASS status_exposes_new_fields")


if __name__ == "__main__":
    test_owner_flow()
    test_nonowner_blocked()
    test_split()
    test_dedup()
    test_rate_limit()
    test_result_is_persisted()
    test_persist_appends_not_overwrites()
    test_denied_tool_is_recorded()
    test_no_save_conv_is_safe()
    test_phone_run_notifies_browser()
    test_notify_after_persist()
    test_safe_plan_returns_none_not_false()
    test_safe_plan_records_denial_and_fires_hook()
    test_safe_plan_tolerates_bad_hook()
    test_reply_echoes_user_question()
    test_reply_echo_truncates_long_question()
    test_progress_text_translates_tools()
    test_progress_text_ignores_noise()
    test_progress_is_throttled()
    test_progress_tool_slot_is_independent()
    test_progress_dedupes_same_text()
    test_progress_streams_to_phone()
    test_no_notify_fn_is_safe()
    # 2026-09-16 新增
    test_open_destructive_allows_delete_file()
    test_destructive_denied_when_switch_off()
    test_tools_denied_when_allow_tools_off()
    test_sensitive_dirs_block_even_when_open()
    test_sensitive_dirs_block_bash_command()
    test_sensitive_dirs_env_extra()
    test_is_under_not_prefix_fooled()
    test_blacklist_not_overbroad()
    test_as_bool_strict()
    test_project_cmd_lists_projects()
    test_project_cmd_lists_empty_projects()
    test_project_cmd_switch_by_index()
    test_project_cmd_switch_by_path()
    test_project_cmd_rejects_bad_input()
    test_project_cmd_not_swallowed_by_agent()
    test_conv_project_dir_falls_back_when_missing()
    test_load_projects_filters_bad_entries()
    test_status_exposes_new_fields()
    print("ALL PASS")

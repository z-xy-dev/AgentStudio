"""端到端验证：手机侧跑完会**主动推送**到浏览器（不用手动刷新页面）。

背景：2026-09-16 用户反馈"怎么还要我主动刷新才会显示对话啊"。
根因是桥接只落盘、不推送。单测只能证明"调了 notify_fn"，本脚本证明
**真实 HTTP+SSE 链路 + 真实桥接对象 + 真实会话落盘**这条链路是通的。

做法（重要，避免自欺）：
  在一个进程里 import server —— 这会构造出真实的 Flask app、真实的
  WeChatBridge（含真实 notify_all → NOTIFY_QUEUES），然后：
    1. 用 Flask 测试客户端开一个 `/api/notifications` 的流式请求（等价于浏览器 EventSource）；
    2. 给**这个** bridge 替换 run_agent_fn（不真调大模型、不花钱），
       再调 `bridge.handle_message(...)` 模拟手机来消息；
    3. 断言从 SSE 流里真的读到了 background_done。

  注意：**不要**去 Import 运行中那个 8999 服务的内部对象（跨进程拿不到），
  也不要去连 8999 —— 那样测的不是同一份内存。这里测的是"同一份代码在
  同一进程里，推送链路是否通"，这正是单测做不到的部分。
"""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS", name)
    else:
        FAIL += 1
        FAILURES.append(name + ((" | " + str(detail)) if detail else ""))
        print("  FAIL", name, ("| " + str(detail)) if detail else "")


def main():
    os.environ.setdefault("AGENTSTUDIO_TEST", "1")
    import server                                       # noqa: E402
    from agent.wechat_backend import IncomingMessage    # noqa: E402

    app = server.app
    client = app.test_client()

    # ---- 1) 打开 SSE 流（等价于浏览器 EventSource）----
    resp = client.get("/api/notifications", buffered=False)
    check("SSE 端点返回 200", resp.status_code == 200, resp.status_code)
    check("Content-Type 是 text/event-stream",
          "text/event-stream" in (resp.headers.get("Content-Type") or ""),
          resp.headers.get("Content-Type"))

    # 后台线程持续读流（流是无限生成器，必须一边读一边让主线程去触发推送）
    received = []
    stop = threading.Event()

    def reader():
        try:
            it = resp.response if hasattr(resp, "response") else resp.iter_encoded()
            for chunk in it:
                if stop.is_set():
                    break
                text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)
                for line in text.splitlines():
                    if line.startswith("data:"):
                        try:
                            received.append(json.loads(line[5:].strip()))
                        except Exception:
                            pass
                if any(e.get("type") == "background_done" for e in received):
                    break
        except Exception as e:  # noqa: BLE001
            received.append({"_error": "%s: %s" % (type(e).__name__, e)})

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    time.sleep(0.8)
    check("订阅后先收到 notify_hello",
          any(e.get("type") == "notify_hello" for e in received),
          [e.get("type") for e in received][:5])

    # ---- 2) 拿到真实桥接，替换 run_agent 后模拟一次手机消息 ----
    # 注意：server 只在 __main__ 里调 init_wechat_bridge()（这是刻意的：避免
    # 同一个 BotID 起第二条长连接把线上那条踢掉）。所以 import 之后 bridge 是 None。
    #
    # ⚠️ 安全闸门：**同一个企业微信机器人只能有一条长连接**，这里有两条路：
    #   - auto_start=true 且线上服务在跑 → init 会再连一次，可能把线上那条踢掉；
    #   - 想安全自检就先停掉 8999 服务，或把 config 的 auto_start 临时置 false，
    #     或设环境变量 WECHAT_E2E_ALLOW_CONNECT=1 明确表示"我知道会连、授权连"。
    bridge = getattr(server, "wechat_bridge", None)
    if bridge is None and os.environ.get("WECHAT_E2E_ALLOW_CONNECT") != "1":
        w = server.config.get("wechat") or {}
        if w.get("auto_start"):
            check("自检不会抢企微长连接（默认拒绝真连）", False,
                  "config.wechat.auto_start=true → 初始化会真连长连接、可能踢掉线上那条。"
                  "请先停掉 8999 服务，或临时把 auto_start 置 false，"
                  "或设 WECHAT_E2E_ALLOW_CONNECT=1 明确授权。")
            stop.set()
            return 1
    if bridge is None:
        try:
            server.init_wechat_bridge()
        except Exception as e:  # noqa: BLE001
            print("  init_wechat_bridge 失败:", e)
        bridge = getattr(server, "wechat_bridge", None)
    if bridge is None:
        check("测试环境有 wechat_bridge（需 config.wechat.enabled=true）", False,
              "bridge 为 None —— 请确认 config.wechat.enabled 及导入期未异常")
        stop.set()
        return 1

    # 白名单与外发都要可控：用桩替换 backend.send_text，避免真发企微消息
    sent_out = []
    orig_send = bridge.backend.send_text
    orig_run = bridge.run_agent_fn
    bridge.backend.send_text = lambda to, t: sent_out.append((to, t))

    def fake_run_agent(new_user, history, project_dir, config, emit,
                       permission_callback, abort_check=None, conv_id="",
                       plan_callback=None):
        emit({"type": "done", "text": "【自检】手机侧跑完了"})
        return [{"role": "user", "content": new_user["content"]},
                {"role": "assistant", "content": "【自检】手机侧跑完了"}]

    bridge.run_agent_fn = fake_run_agent
    # 确保白名单放行这个测试用户
    orig_allow = bridge.owner_allowlist
    bridge.owner_allowlist = list(set((orig_allow or []) + ["ZhouXingYu", "selftest"]))

    got = []
    try:
        bridge.handle_message(IncomingMessage(
            from_user="ZhouXingYu",
            text="【自检】触发推送",
            msg_id="selftest-" + str(int(time.time() * 1000)),
        ))
        deadline = time.time() + 15
        while time.time() < deadline:
            got = [e for e in received if e.get("type") == "background_done"]
            if got:
                break
            time.sleep(0.3)
    finally:
        bridge.run_agent_fn = orig_run
        bridge.backend.send_text = orig_send
        bridge.owner_allowlist = orig_allow
        stop.set()

    # ---- 3) 断言 ----
    if not got:
        check("收到 background_done 推送", False,
              "received=%s errs=%s" % ([e.get("type") for e in received],
                                       [e.get("_error") for e in received if "_error" in e]))
        print("=" * 60)
        print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
        for x in FAILURES:
            print("   -", x)
        print("=" * 60)
        return 1

    ev = got[-1]
    check("收到 background_done 推送", True)
    cid = ev.get("conversation_id")
    check("推送带 conversation_id", bool(cid), json.dumps(ev, ensure_ascii=False)[:200])
    check("推送标明 via=wechat", ev.get("via") == "wechat",
          json.dumps(ev, ensure_ascii=False)[:200])
    check("推送带来源标签（手机）", "手机" in (ev.get("source") or ""),
          json.dumps(ev, ensure_ascii=False)[:200])
    check("推送带摘要", bool(ev.get("summary")),
          json.dumps(ev, ensure_ascii=False)[:200])
    check("回复也已外发（企微侧仍收到）", bool(sent_out), sent_out[:1])

    # ---- 4) 落盘校验：推送之后，会话文件里确实有内容 ----
    if cid:
        conv = server.load_conversation(cid)
        check("该会话已落盘", isinstance(conv, dict), repr(conv)[:120])
        if isinstance(conv, dict):
            check("落盘 messages 非空",
                  len(conv.get("messages") or []) > 0,
                  "messages=%d" % len(conv.get("messages") or []))
            check("会话带 via=wechat 标记", conv.get("via") == "wechat",
                  str(conv.get("via")))
        # 清理：把自检会话挪走，别污染真实会话列表
        try:
            server._trash(server.conv_path(cid))
            print("  （已清理自检会话 %s）" % cid)
        except Exception:
            pass

    print("=" * 60)
    print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
    if FAILURES:
        print("失败项:")
        for x in FAILURES:
            print("   -", x)
    print("=" * 60)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

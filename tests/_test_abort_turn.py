# -*- coding: utf-8 -*-
"""验证：中止标记按 turn（轮次）隔离，多标签同会话互不误中止。

1. _register_turn / _unregister_turn 登记与清理
2. 带 turn_id 的 abort 只停那一轮
3. 不带 turn_id 的 abort 停掉该会话全部活跃轮次（兼容旧语义）
4. 其它会话的 turn 不受影响
5. turn 结束后登记被清空（不泄漏）
"""
import sys, os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

ok = []
bad = []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

def _reset():
    server.ABORT.clear()
    server.ACTIVE_TURNS.clear()

try:
    # ---- 1. 登记 / 清理 ----
    _reset()
    server._register_turn("convA", "t1")
    chk("登记后 turn 在册", "t1" in server.ACTIVE_TURNS.get("convA", set()))
    chk("登记后标记为 False", server.ABORT.get("t1") is False)
    server._unregister_turn("convA", "t1")
    chk("清理后 turn 注销", "convA" not in server.ACTIVE_TURNS)
    chk("清理后标记删除", "t1" not in server.ABORT)

    # ---- 2/3/4. abort 端点行为 ----
    _reset()
    server._register_turn("convA", "tA1")
    server._register_turn("convA", "tA2")   # 同会话第二个标签页
    server._register_turn("convB", "tB1")

    with server.app.test_client() as cli:
        # 带 turn_id：只停 tA1，tA2 / convB 不受影响
        r = cli.post("/api/chat/abort/convA", json={"turn_id": "tA1"})
        chk("带 turn_id 返回 ok", r.status_code == 200 and r.get_json().get("ok") is True)
        chk("tA1 被中止", server.ABORT.get("tA1") is True)
        chk("同会话另一轮不受影响", server.ABORT.get("tA2") is False)
        chk("其它会话不受影响", server.ABORT.get("tB1") is False)

        # 不带 turn_id：停掉 convA 全部活跃轮次，convB 仍不受影响
        r2 = cli.post("/api/chat/abort/convA", json={})
        chk("整会话 abort 返回 ok", r2.status_code == 200)
        chk("tA1 仍中止", server.ABORT.get("tA1") is True)
        chk("tA2 被整会话中止", server.ABORT.get("tA2") is True)
        chk("convB 仍不受影响", server.ABORT.get("tB1") is False)

        # 无 body 的旧客户端（fetch 不带 JSON）也不炸
        r3 = cli.post("/api/chat/abort/convB")
        chk("旧客户端无 body 不炸", r3.status_code == 200)
        chk("convB 被整会话中止", server.ABORT.get("tB1") is True)

    # ---- 5. 多轮清理后集合为空 ----
    _reset()
    server._register_turn("convC", "t1")
    server._register_turn("convC", "t2")
    server._unregister_turn("convC", "t1")
    server._unregister_turn("convC", "t2")
    chk("全部结束后 conv 键被移除", "convC" not in server.ACTIVE_TURNS)

    # ---- 6. 重复清理幂等 ----
    server._unregister_turn("convC", "t1")
    chk("重复清理不抛错", True)
finally:
    _reset()

print("PASS %d / FAIL %d" % (len(ok), len(bad)))
for b in bad:
    print("  FAIL:", b)
sys.exit(1 if bad else 0)

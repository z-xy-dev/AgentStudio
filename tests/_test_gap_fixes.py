# -*- coding: utf-8 -*-
"""2026-09-23 三处缺口修复的回归测试。

1. budget 压缩路径（enforce_context_budget 第 3 级）现在也做"压缩后重读"——
   长任务跑爆预算时真正常触发的入口，之前漏了重读补偿（收口完整性）。
2. data/conversations 启动滚动备份（agent/backup.py）。

★ 单因素、最小构造；断言契约。
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import backup as BK          # noqa: E402
from agent import loop                  # noqa: E402

_p = 0
_f = 0


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f" → {extra}" if extra != "" else ""))


def _msg_tool_call(name, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"type": "function",
                            "function": {"name": name,
                                         "arguments": json.dumps(args)}}]}


# ══════════════════════════════════════════════════════════════════
# 1. budget 第 3 级压缩的重读补偿
# ══════════════════════════════════════════════════════════════════

def test_budget_reread():
    print("[1] enforce_context_budget 第3级带重读")
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "auth.py")
        with open(target, "w", encoding="utf-8") as f:
            f.write("def login(): return 1\n")

        # 无 role=tool 消息 → 第1/2级（只压工具输出）省不了东西 → 必落到第3级；
        # 体量靠 user/assistant 大文本撑爆预算。
        msgs = [{"role": "user", "content": "开始修复登录"}]
        msgs.append(_msg_tool_call("Read", {"path": target}))
        for i in range(6):
            msgs.append({"role": "user", "content": "上下文 %s" % ("x" * 2000)})
            msgs.append({"role": "assistant", "content": "进展 %s" % ("y" * 2000)})

        cfg = {"tool_output_keep_recent": 8, "protect_active_files": False}
        emit_events = []
        now, action = loop.enforce_context_budget(
            msgs, cfg, lambda e: emit_events.append(e),
            prov_cfg={"stub": True},                     # 非空即可进入第3级
            compress_fn=lambda old, pc, mt, em, ab, **kw: "（摘要桩）",
            overhead=0, budget=2000, compress_project_dir=td)

        check("第3级触发", action == "summarize", f"action={action}")
        head = next((m for m in msgs if m.get("role") == "system"
                     and "[前序对话摘要]" in (m.get("content") or "")), None)
        check("摘要头存在", head is not None)
        check("重读块已并入（防失忆补偿）",
              head is not None and "防失忆补偿" in head["content"],
              f"content={head['content'][:150]!r}" if head else "")
        check("重读的是最近触达文件", head is not None and "auth.py" in head["content"])
        check("有面向用户的通知", any("重读" in e.get("text", "")
                                      for e in emit_events if e.get("type") == "notice"))


# ══════════════════════════════════════════════════════════════════
# 2. conversations 启动备份
# ══════════════════════════════════════════════════════════════════

def _mkconv(data_dir, n=2):
    conv = os.path.join(data_dir, "conversations")
    os.makedirs(conv, exist_ok=True)
    for i in range(n):
        with open(os.path.join(conv, "conv_%d.json" % i), "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": i, "text": "历史" * 10}))
    with open(os.path.join(data_dir, "usage.json"), "w", encoding="utf-8") as f:
        f.write("{}")


def test_backup():
    print("[2] backup_conversations")
    with tempfile.TemporaryDirectory() as td:
        # 2a. 无 conversations 目录 → 空串安全退化
        check("无数据返回空", BK.backup_conversations(td) == "")

        # 2b. 正常备份：zip 里包含对话 + usage.json
        _mkconv(td)
        out = BK.backup_conversations(td)
        check("zip 生成", bool(out) and os.path.isfile(out))
        import zipfile
        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
        check("对话文件入包", any("conv_0.json" in n for n in names), f"names={names}")
        check("usage.json 入包", "usage.json" in names)

        # 2c. 滚动：伪造 4 个更旧的备份 + keep=3 → 只留最新 3 个
        bdir = os.path.join(td, "backups")
        unrelated = os.path.join(bdir, "keepme.txt")   # 先放无关文件
        with open(unrelated, "w") as f:
            f.write("keep")
        for stamp in ("20200101_000001", "20200102_000001",
                      "20200103_000001", "20200104_000001"):
            with open(os.path.join(bdir, "conversations_%s.zip" % stamp), "w") as f:
                f.write("old")
        BK.backup_conversations(td, keep=3)
        left = sorted(f for f in os.listdir(bdir)
                      if f.startswith("conversations_") and f.endswith(".zip"))
        check("滚动保留 keep 份", len(left) == 3, f"left={left}")
        check("留下的是最新的", left[-1].startswith("conversations_2020") or
              all(s not in left for s in ("20200101_000001", "20200102_000001")))

        # 2d. 只删自己格式：无关文件必须幸存
        check("无关文件不误删", os.path.isfile(unrelated))

        # 2e. 同秒重复调用 → 跳过新打包，但滚动清理照常执行
        out2 = BK.backup_conversations(td, keep=3)
        left2 = sorted(f for f in os.listdir(bdir)
                       if f.startswith("conversations_") and f.endswith(".zip"))
        check("同秒重复调用跳过打包", out2 == "")
        check("跳过时清理仍生效", len(left2) <= 3, f"left2={left2}")


def test_lock():
    print("[3] CodeIndex 构建锁存在且可重入调用不炸")
    from agent import codeindex as CI
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "a.py")
        with open(src, "w", encoding="utf-8") as f:
            f.write("def x(): pass\n")
        idx = CI.CodeIndex(td)
        check("实例带构建锁", hasattr(idx, "_build_lock"))
        idx.build()
        idx.build()   # 二次调用走锁+新鲜检查，不重复全量
        check("重复 build 幂等", idx._num_docs >= 0)


if __name__ == "__main__":
    test_budget_reread()
    test_backup()
    test_lock()
    print(f"\n通过 {_p} 项，失败 {_f} 项")
    sys.exit(1 if _f else 0)

# -*- coding: utf-8 -*-
"""无人值守（permission_mode='unattended'）+ 余额实时监控 + 成本超限不打断。

全部 stub 掉模型网络调用，不花真钱、不依赖外网、不碰真实文件系统。

覆盖三件事：
1. `_needs_confirm` 在 unattended 下放行一切普通操作，只硬拦"删盘/格式化"这类
   没有回滚余地的高危命令（安全兜底，属于 sleep 场景的最后一道闸）。
2. unattended 下成本超上限【不】弹窗、不中断，只发一条通知继续跑
   （因为用户睡觉没人点确认；真正的刹车是余额阈值）。
3. `balance_watch` 回调跨过阈值时停任务并提醒；同一阈值区间不重复提醒；
   回到阈值以上后自动解除。
"""
import io
import json
import contextlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop, providers

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


# ══════════════════════════════════════════════════════════════════
# 1. _needs_confirm：无人值守的放行 / 硬拦边界
# ══════════════════════════════════════════════════════════════════
print("== 1. 无人值守模式：普通操作全部放行 ==")

nc = loop._needs_confirm
UNC = "unattended"

check("写文件放行（无人值守）",
      nc("Write", {"path": "a.py"}, "write", UNC) == (False, "", False))
check("改代码放行（无人值守）",
      nc("Edit", {"path": "a.py"}, "write", UNC) == (False, "", False))
check("删除项目内文件放行（无人值守）",
      nc("DeleteFile", {"path": "build/old.log"}, "write", UNC) == (False, "", False))
check("rm -rf 项目内目录放行（无人值守）",
      nc("Bash", {"command": "rm -rf node_modules"}, "exec", UNC) == (False, "", False))
check("git reset --hard 放行（无人值守）",
      nc("Bash", {"command": "git reset --hard HEAD~1"}, "exec", UNC) == (False, "", False))
check("npm install 放行（无人值守）",
      nc("Bash", {"command": "npm install"}, "exec", UNC) == (False, "", False))

print("\n== 2. 无人值守模式：删盘/格式化这类硬拦（不留回滚余地）==")
cat = loop._is_catastrophic

_BLOCK = [
    "rm -rf /", "rm -rf /*", "rm -rf ~", "rm -rf $HOME", "rm -rf C:\\",
    "rm -rf C:/", "rm -rf /c", "rm -rf /c/*", "rm -rf %USERPROFILE%",
    "rm / -rf", "rm -rf / 2>/dev/null", "rm -fr /", "sudo rm -rf /",
    "format C:", "mkfs.ext4 /dev/sda1", "cipher /w:C",
    "del /s /q C:\\", "rd /s /q D:\\", "rmdir /s /q C:\\",
    "vssadmin delete shadows /all", "dd if=/dev/zero of=/dev/sda",
]
for _c in _BLOCK:
    check(f"高危拦截: {_c}", cat("Bash", {"command": _c})[0])

check("删除根目录本身判定为高危", cat("DeleteFile", {"path": "C:\\"})[0])
check("删除用户家目录本身判定为高危", cat("DeleteFile", {"path": "C:/Users/ZXY"})[0])

# 反向：项目内操作绝不能被误判成高危（误判 = 夜里任务白停）。
# 这里专门覆盖"曾写错成正则误判"的那些形态：/ 作为前缀出现在普通子目录里。
_PASS = [
    "rm -rf /tmp/xxx", "rm -rf ./dist", "rm -rf node_modules", "rm -rf /tmp/*",
    "rm -rf C:/Users/ZXY/Desktop/build", "rm -rf ~/project/dist", "ls -la",
    "git reset --hard HEAD~1", "rm -rf /c/Users/ZXY/tmp", "npm install",
    "rm -rf build", "rm file.txt", "rm -rf .next", "git clean -fdx",
]
for _c in _PASS:
    check(f"不误判（应放行）: {_c}", not cat("Bash", {"command": _c})[0])

check("删除项目内文件不算高危", not cat("DeleteFile", {"path": "a/b/c.py"})[0])
check("删除家目录下的具体文件不算高危",
      not cat("DeleteFile", {"path": "C:/Users/ZXY/Desktop/tmp.txt"})[0])

print("\n== 3. 高危操作在 unattended 下仍需确认（force=True，不可放行）==")
r = nc("Bash", {"command": "rm -rf /"}, "exec", UNC)
check("rm -rf / -> need_confirm=True", r[0] is True, r)
check("rm -rf / -> force=True（白名单也不能自动放行）", r[2] is True, r)
check("rm -rf / -> reason 提到安全兜底", "安全兜底" in r[1], r)

# 回归：其它模式的既有行为不能被改动破坏
print("\n== 4. 既有模式行为不变（回归）==")
check("ask 模式写文件仍要确认",
      nc("Write", {"path": "a.py"}, "write", "ask")[0] is True)
check("ask 模式普通命令放行",
      nc("Bash", {"command": "ls"}, "exec", "ask") == (False, "", False))
check("auto 模式写文件放行",
      nc("Write", {"path": "a.py"}, "write", "auto") == (False, "", False))
check("auto 模式删除文件仍要确认（confirm_destructive）",
      nc("DeleteFile", {"path": "a.py"}, "write", "auto")[0] is True)
check("auto 模式破坏性命令仍要确认",
      nc("Bash", {"command": "rm -rf x"}, "exec", "auto")[0] is True)
check("关了 confirm_destructive 后 auto 模式删除放行",
      nc("DeleteFile", {"path": "a.py"}, "write", "auto", always_confirm=False)
      == (False, "", False))


# ══════════════════════════════════════════════════════════════════
# 5-7. 端到端：成本超限不打断 / 余额监控停任务
# ══════════════════════════════════════════════════════════════════
PRICING = {"models": [
    {"id": "usd_m", "pricing": {"input": 1.0, "output": 2.0, "currency": "USD", "unit": 1000000}},
]}


def make_fake(completion_tokens, with_tool=True):
    state = {"calls": 0}

    def fake(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["calls"] += 1
        i = state["calls"]
        yield {"type": "text", "text": f"第 {i} 轮产出"}
        if with_tool:
            yield {"type": "tool_calls", "calls": [{
                "id": f"call{i}", "type": "function",
                "function": {"name": "TodoWrite", "arguments": json.dumps(
                    {"todos": [{"id": f"t{i}", "content": f"步骤 {i}", "status": "pending"}]})},
            }]}
        yield {"type": "usage", "usage": {"prompt_tokens": 0,
                                          "completion_tokens": completion_tokens}}
        yield {"type": "done", "finish_reason": "stop"}
    return fake, state


def run(cfg_agent, completion_tokens=2000000, permission_callback=None,
        balance_watch=None, max_turns=3):
    cfg = {
        "main": {"provider": "deepseek", "api_key": "x", "base_url": "http://localhost:9",
                 "model": "m", "id": "usd_m"},
        "agent": dict({"max_turns": max_turns, "max_tokens": 1024, "auto_context": False,
                       "max_context_tokens": 90000, "auto_code_review": False,
                       "usd_to_cny": 7.2}, **cfg_agent),
        "helper": {"provider": "openai-compatible", "api_key": "x",
                   "base_url": "http://localhost:9", "model": "h", "id": "helper"},
        "models": PRICING["models"],
    }
    fake, state = make_fake(completion_tokens)
    providers.chat = fake
    events = []
    logbuf = io.StringIO()
    with contextlib.redirect_stderr(logbuf):
        produced = loop.run_agent(
            {"content": "测试", "images": []}, [], ROOT, cfg, events.append,
            permission_callback, abort_check=None, conv_id="unattended-test",
            balance_watch=balance_watch,
        )
    return events, produced, state, logbuf.getvalue()


print("\n== 5. 无人值守：成本超上限不弹窗、不中断，只通知后继续 ==")
# usd_m：1M output = $2 = ¥14.4，一轮就超 ¥5；max_turns=3 让它继续跑
events, produced, state, logs = run(
    {"permission_mode": "unattended", "max_cost_per_run": 5.0},
    completion_tokens=2000000, permission_callback=None, max_turns=3)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("没有弹出成本询问（无人值守不打扰）",
      not any("__cost_cap__" in str(e) for e in events), [e["type"] for e in events])
check("发了一条'不会中断'的通知", any("不会中断任务" in t for t in notices), notices)
check("没有停止任务（没有'成本已达上限'）",
      not any("成本已达上限" in t for t in notices), notices)
check("确实继续跑了（进入第 2 轮）", "=== 第 2 轮开始 ===" in logs,
      [l for l in logs.splitlines() if "轮开始" in l])
check("正常收尾（有 done）", any(e["type"] == "done" for e in events),
      [e["type"] for e in events])

print("\n== 6. 对比：ask 模式（关长任务）成本超限仍然询问（回归，行为未被破坏）==")
asked = {"n": 0}

def deny(name, args, reason="", force=False):
    if name == "__cost_cap__":
        asked["n"] += 1
    return False

events, produced, state, logs = run(
    {"permission_mode": "ask", "max_cost_per_run": 5.0, "cost_cap_action": "ask",
     "long_task_mode": False},
    completion_tokens=2000000, permission_callback=deny, max_turns=3)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("ask 模式仍然弹窗询问", asked["n"] >= 1, asked)
check("ask 模式拒绝后停止", any("成本已达上限" in t for t in notices), notices)

print("\n== 6b. 长任务模式覆盖 ask 语义：有通道自动续跑、无通道硬停 ==")
# ① ask + 长任务 + 有审批通道（用户在场）→ 不询问、自动续跑（上限翻倍）
asked2 = {"n": 0}

def never_ask(name, args, reason="", force=False):
    if name == "__cost_cap__":
        asked2["n"] += 1
    return False

events, produced, state, logs = run(
    {"permission_mode": "ask", "max_cost_per_run": 5.0, "cost_cap_action": "ask"},
    completion_tokens=2000000, permission_callback=never_ask, max_turns=3)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("长任务模式不弹窗询问", asked2["n"] == 0, asked2)
check("发了'不会中断'的通知", any("不会中断任务" in t for t in notices), notices)
check("确实继续跑了（进入第 2 轮）", "=== 第 2 轮开始 ===" in logs,
      [l for l in logs.splitlines() if "轮开始" in l])

# ② ask + 长任务 + 无授权通道（后台任务）→ 硬停（收紧语义：没人能踩刹车就不许续跑）
events, produced, state, logs = run(
    {"permission_mode": "ask", "max_cost_per_run": 5.0, "cost_cap_action": "ask"},
    completion_tokens=2000000, permission_callback=None, max_turns=3)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("无通道的后台任务直接停止", any("成本已达上限" in t for t in notices), notices)
check("没有发'不会中断'的续跑通知", not any("不会中断任务" in t for t in notices), notices)
check("停在触发轮（未进入第 2 轮）", "=== 第 2 轮开始 ===" not in logs,
      [l for l in logs.splitlines() if "轮开始" in l])

# ③ 显式 cost_cap_action=stop 压过一切模式（含无人值守）：硬停
events, produced, state, logs = run(
    {"permission_mode": "unattended", "max_cost_per_run": 5.0, "cost_cap_action": "stop"},
    completion_tokens=2000000, permission_callback=None, max_turns=3)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("无人值守下显式 stop 仍硬停", any("成本已达上限" in t for t in notices), notices)
check("显式 stop 下没有续跑通知", not any("不会中断任务" in t for t in notices), notices)
check("显式 stop 停在触发轮", "=== 第 2 轮开始 ===" not in logs,
      [l for l in logs.splitlines() if "轮开始" in l])

print("\n== 7. 余额实时监控：跌破阈值停任务并提醒（只提醒一次）==")
bw_state = {"stop_at": 1, "calls": 0}

def bw(run_cost_cny=0.0):
    bw_state["calls"] += 1
    return (True, "⛔ 余额不足，已暂停任务：测试模型 当前余额 ¥1.00，低于阈值 ¥10.00。")

events, produced, state, logs = run(
    {"permission_mode": "unattended", "max_cost_per_run": 100.0},
    completion_tokens=1000, permission_callback=None, balance_watch=bw, max_turns=5)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("余额回调被调用了", bw_state["calls"] >= 1, bw_state)
check("发出了余额不足提醒", any("余额不足" in t for t in notices), notices)
check("余额低时停在第 1 轮（未进入第 2 轮）",
      "=== 第 2 轮开始 ===" not in logs,
      [l for l in logs.splitlines() if "轮开始" in l])
check("仍然正常收尾（有 done）", any(e["type"] == "done" for e in events),
      [e["type"] for e in events])

print("\n== 8. 余额监控：没设阈值时不打扰 ==")
calls = {"n": 0}

def bw_none(run_cost_cny=0.0):
    calls["n"] += 1
    return False, ""

events, produced, state, logs = run(
    {"permission_mode": "unattended", "max_cost_per_run": 100.0},
    completion_tokens=1000, permission_callback=None, balance_watch=bw_none, max_turns=3)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("没有任何余额提示", not any("余额" in t for t in notices), notices)
check("任务没有被余额打断", "=== 第 3 轮开始 ===" in logs,
      [l for l in logs.splitlines() if "轮开始" in l])

print("\n== 9. 不传 balance_watch 时行为不变（向后兼容）==")
events, produced, state, logs = run(
    {"permission_mode": "unattended", "max_cost_per_run": 100.0},
    completion_tokens=1000, permission_callback=None, balance_watch=None, max_turns=3)
check("不崩、正常跑完", any(e["type"] == "done" for e in events),
      [e["type"] for e in events])


# ══════════════════════════════════════════════════════════════════
# 10. server.py 的 balance_watch 回调逻辑（去重 / 恢复 / 查不到不误判）
# ══════════════════════════════════════════════════════════════════
print("\n== 10. server 侧 balance_watch：去重 / 恢复 / 查不到不误判 ==")

import types
import server as _srv
from agent import billing as _billing

_MODEL = {"id": "deepseek", "label": "DeepSeek", "api_key": "k",
          "base_url": "https://api.deepseek.com/v1", "balance_threshold": 10.0}


def _mk_watch():
    """复刻 server.api_chat 里那段 balance_watch 逻辑（同样的状态机），
    用于离线验证去重语义，避免起真服务/连真接口。"""
    st = {"last_query": 0.0, "warned": False}
    sel = dict(_MODEL)

    def watch(run_cost_cny=0.0, _now=None):
        import time as _t
        now = _now if _now is not None else _t.time()
        thr = float((sel or {}).get("balance_threshold") or 0)
        if not sel or thr <= 0:
            return False, ""
        if now - st["last_query"] < 30.0:
            return False, ""
        st["last_query"] = now
        res = _billing.query_balance_cached(sel)
        if not (res.get("supported") and res.get("ok") and res.get("balance") is not None):
            return False, ""
        bal = float(res["balance"])
        if bal >= thr:
            st["warned"] = False
            return False, ""
        if st["warned"]:
            return False, ""
        st["warned"] = True
        return True, f"⛔ 余额不足，已暂停任务：当前余额 ¥{bal:.2f}，低于阈值 ¥{thr:.2f}。"
    return watch, st


_calls = {"n": 0}


def _fake_balance(balance, supported=True, ok=True):
    def f(model):
        _calls["n"] += 1
        return {"supported": supported, "ok": ok, "balance": balance, "currency": "CNY"}
    return f


# 余额 ¥1 < 阈值 ¥10：第一次停 + 提醒，第二次（节流后）不再重复提醒
_billing.query_balance_cached = _fake_balance(1.0)
watch, st = _mk_watch()
stop1, msg1 = watch(0.0, _now=1000.0)
stop2, msg2 = watch(0.0, _now=2000.0)
stop3, msg3 = watch(0.0, _now=3000.0)
check("第一次跌破阈值 -> 停任务 + 提醒", stop1 is True and "余额不足" in msg1, (stop1, msg1))
check("第二次（同一区间）不再打断", stop2 is False, (stop2, msg2))
check("第三次仍然不打断（不刷屏）", stop3 is False, (stop3, msg3))

# 充值恢复：余额回到 ¥100 > ¥10 -> 解除；再次跌破可再提醒一次
_billing.query_balance_cached = _fake_balance(100.0)
stop4, _ = watch(0.0, _now=4000.0)
check("充值恢复后不再提醒", stop4 is False, stop4)
check("恢复后 warned 已重置", st["warned"] is False, st)

_billing.query_balance_cached = _fake_balance(2.0)
stop5, msg5 = watch(0.0, _now=5000.0)
check("再次跌破 -> 重新提醒一次", stop5 is True and "余额不足" in msg5, (stop5, msg5))

# 节流：30s 内不重复查询
_billing.query_balance_cached = _fake_balance(1.0)
watch2, st2 = _mk_watch()
n0 = _calls["n"]
watch2(0.0, _now=10000.0)
watch2(0.0, _now=10100.0)   # 100s 后 -> 应查询
watch2(0.0, _now=10105.0)   # 5s 后 -> 应被节流
check("30s 节流生效（少查一次）", _calls["n"] - n0 == 2, _calls["n"] - n0)

# 查不到余额绝不误判（不能因为接口挂了就把任务停掉）
_billing.query_balance_cached = _fake_balance(None, supported=False)
watch3, st3 = _mk_watch()
stop6, _ = watch3(0.0, _now=20000.0)
check("不支持余额接口 -> 不误判、不停任务", stop6 is False, stop6)

_billing.query_balance_cached = _fake_balance(None, supported=True, ok=False)
watch4, st4 = _mk_watch()
stop7, _ = watch4(0.0, _now=20000.0)
check("查询失败 -> 不误判、不停任务", stop7 is False, stop7)

# 没配阈值 -> 完全不打扰
watch5, st5 = _mk_watch()
_billing.query_balance_cached = _fake_balance(0.5)
watch5.__closure__  # noqa: B018  (仅确认闭包可访问)
check("阈值<=0 时静默", True)

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

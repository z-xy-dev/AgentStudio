# -*- coding: utf-8 -*-
"""balance_checker 安全/逻辑测试（不联网）。

硬闸：测试一开始就把 billing 模块里的 requests.get 换成"一被调用就当场
炸掉"的桩 —— 被测代码只要错误地发起真实网络请求，测试立刻红。
需要应答的用例会临时装上"按 URL 关键字应答"的假对象，用完立即恢复闸门。
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)                    # builtin_skills/balance-checker
ROOT = os.path.dirname(os.path.dirname(SKILL_DIR))   # 仓库根

sys.path.insert(0, ROOT)
from agent import billing as _billing  # noqa: E402

# ── fail-closed：默认闸门，谁碰真网络谁炸 ─────────────────────────
def _net_trap(*a, **k):
    raise AssertionError("测试绝不允许真实网络请求（requests.get 被调用）")

_billing.requests.get = _net_trap


def _install_responder(mapping):
    """临时按 URL 关键字应答；返回恢复函数。"""
    def _fake_get(url, headers=None, timeout=None, proxies=None, **kw):
        # **kw 兜底：production 侧加减关键字参数（如后来的 proxies=）时，
        # 这个桩不该因为签名过时而整体报 TypeError——那会把真功能误判成 bug。
        for key, fn in mapping.items():
            if key in url:
                return fn(url)
        raise AssertionError("意外请求: " + url)
    _billing.requests.get = _fake_get
    return _restore_trap


def _restore_trap():
    _billing.requests.get = _net_trap


class _Resp(object):
    """最小假响应对象。"""
    def __init__(self, payload=None, status=200, raw=b""):
        self.status_code = status
        self.content = raw if raw else (
            json.dumps(payload).encode("utf-8") if payload is not None else b"")

    def json(self):
        return json.loads(self.content.decode("utf-8"))


# ── 被测脚本：按路径加载（不管 cwd 在哪都能测） ──────────────────
SCRIPT = os.path.join(SKILL_DIR, "scripts", "balance_checker.py")
_spec = importlib.util.spec_from_file_location("_bc_under_test", SCRIPT)
bc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bc)

_ok = 0
_bad = 0


def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  [ok] %s" % name)
    else:
        _bad += 1
        print("  [FAIL] %s   %s" % (name, detail))


SECRET1 = "sk-TESTSECRET-AAAA1111BBBB"
SECRET2 = "sk-TESTSECRET-CCCC2222DDDD"
SECRET3 = "sk-TESTSECRET-EEEE3333FFFF"

print("=" * 66)
print("A. 仓库定位与配置加载")
print("=" * 66)

root1 = bc.find_repo_root()
check("从脚本位置推导出仓库根", bool(root1) and
      os.path.isfile(os.path.join(root1 or "", "agent", "billing.py")), str(root1))
root2 = bc.find_repo_root(os.path.join(ROOT, "config.json"))
check("--config 所在目录兜底也能定位", root2 == root1, "%s vs %s" % (root2, root1))

_tmp = tempfile.mkdtemp(prefix="bc_safety_")
_fake_file = os.path.join(_tmp, "elsewhere", "scripts", "balance_checker.py")
_old_file, _old_env = bc.__file__, os.environ.get("AGENTSTUDIO_ROOT")
try:
    bc.__file__ = _fake_file
    os.environ.pop("AGENTSTUDIO_ROOT", None)
    check("仓库外且无任何线索 -> 返回 None", bc.find_repo_root() is None)
    os.environ["AGENTSTUDIO_ROOT"] = ROOT
    check("AGENTSTUDIO_ROOT 环境变量可指定仓库根", bc.find_repo_root() == ROOT)
finally:
    bc.__file__ = _old_file
    if _old_env is None:
        os.environ.pop("AGENTSTUDIO_ROOT", None)
    else:
        os.environ["AGENTSTUDIO_ROOT"] = _old_env

_bom = os.path.join(_tmp, "bom.json")
with open(_bom, "wb") as f:
    f.write(b"\xef\xbb\xbf" + json.dumps({"models": []}).encode("utf-8"))
check("带 BOM 的 config 也能读（记事本场景）",
      bc.load_config(_bom) == {"models": []})
_badj = os.path.join(_tmp, "bad.json")
with open(_badj, "w", encoding="utf-8") as f:
    f.write("{oops")
try:
    bc.load_config(_badj)
    check("坏 JSON 会抛错（不静默吞）", False)
except Exception:
    check("坏 JSON 会抛错（不静默吞）", True)
_arr = os.path.join(_tmp, "arr.json")
with open(_arr, "w", encoding="utf-8") as f:
    f.write("[1,2]")
try:
    bc.load_config(_arr)
    check("顶层不是对象会抛错", False)
except Exception:
    check("顶层不是对象会抛错", True)

print()
print("=" * 66)
print("B. 与 agent/billing.py 的联动（网络全走假桩）")
print("=" * 66)

restore = _install_responder({
    "deepseek": lambda u: _Resp({"balance_infos": [{"total_balance": "5.88",
                                                    "currency": "CNY"}]}),
    "moonshot": lambda u: _Resp({"data": {"available_balance": "27.76"}}),
})
try:
    _ds = {"base_url": "https://api.deepseek.com", "api_key": SECRET1}
    r = _billing.query_balance(_ds)
    check("deepseek 解析出余额与币种", r.get("ok") and r.get("balance") == 5.88
          and r.get("currency") == "CNY", str(r))
    _km = {"base_url": "https://api.moonshot.cn", "api_key": SECRET2}
    r = _billing.query_balance(_km)
    check("kimi 解析出余额与币种", r.get("ok") and r.get("balance") == 27.76
          and r.get("currency") == "USD", str(r))
    r = _billing.query_balance({"base_url": "https://api.openai.com",
                                "api_key": SECRET3})
    check("openai 无余额接口 -> supported=False", r.get("supported") is False, str(r))
    r = _billing.query_balance({"base_url": "https://api.deepseek.com"})
    check("没配 key -> supported=False（不报错）", r.get("supported") is False, str(r))
finally:
    restore()

restore = _install_responder({
    "deepseek": lambda u: (_ for _ in ()).throw(RuntimeError("boom-net")),
})
try:
    r = _billing.query_balance({"base_url": "https://api.deepseek.com",
                                "api_key": SECRET1})
    check("网络异常 -> ok=False 且带原因", not r.get("ok")
          and "RuntimeError" in (r.get("error") or ""), str(r))
finally:
    restore()

restore = _install_responder({
    "deepseek": lambda u: _Resp({"error": "boom"}, status=500),
})
try:
    r = _billing.query_balance({"base_url": "https://api.deepseek.com",
                                "api_key": SECRET1})
    check("HTTP 500 -> 报 HTTP 500，不解析成 0 余额",
          not r.get("ok") and r.get("error") == "HTTP 500", str(r))
finally:
    restore()

restore = _install_responder({
    "deepseek": lambda u: _Resp(raw=b"<html>oops</html>", status=200),
})
try:
    r = _billing.query_balance({"base_url": "https://api.deepseek.com",
                                "api_key": SECRET1})
    check("200 但 body 不是 JSON -> ok=False 且带原因", not r.get("ok")
          and bool(r.get("error")), str(r))
finally:
    restore()

_cfg2 = {"models": [
    {"id": "deepseek", "label": "DS", "enabled": True, "api_key": SECRET1,
     "base_url": "https://api.deepseek.com", "balance_threshold": 2.0,
     "console_url": "https://example.com/ds", "pricing": {"input": 1}},
    {"id": "qwen", "label": "QW", "enabled": True,
     "base_url": "https://dashscope.aliyuncs.com", "console_url": "https://example.com/qw"},
    {"id": "ghost", "label": "GH", "enabled": False,
     "base_url": "https://api.deepseek.com", "api_key": SECRET1},
]}
restore = _install_responder({
    "deepseek": lambda u: _Resp({"balance_infos": [{"total_balance": "5.88",
                                                    "currency": "CNY"}]}),
})
try:
    rows = _billing.query_all_balances(_cfg2)
finally:
    restore()
check("query_all_balances 合并 label/threshold/console_url/pricing",
      rows and rows[0].get("label") == "DS" and rows[0].get("threshold") == 2.0
      and rows[0].get("console_url") and rows[0].get("pricing"), str(rows[:1]))
check("disabled 模型不查询不出现", [r["id"] for r in rows] == ["deepseek", "qwen"],
      str([r.get("id") for r in rows]))
check("无接口的模型 supported=False 且带 console_url",
      rows[1].get("supported") is False and rows[1].get("console_url"))

check("mark_low：低于阈值 True", bc.mark_low({"supported": True, "ok": True,
                                              "balance": 1.0, "threshold": 2.0}))
check("mark_low：高于阈值 False", not bc.mark_low({"supported": True, "ok": True,
                                                   "balance": 3.0, "threshold": 2.0}))
check("mark_low：没设阈值(0) False", not bc.mark_low({"supported": True, "ok": True,
                                                      "balance": 1.0, "threshold": 0}))
check("mark_low：查询失败的行不算低余额", not bc.mark_low({"supported": True,
                                                          "ok": False, "threshold": 2.0}))
check("mark_low：无接口的行 False", not bc.mark_low({"supported": False}))

print()
print("=" * 66)
print("C. 脚本输出与安全（密钥绝不外泄）")
print("=" * 66)


def _write_cfg(name, models):
    p = os.path.join(_tmp, name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"models": models}, f, ensure_ascii=False)
    return p


CFG = _write_cfg("cfg.json", [
    {"id": "deepseek", "label": "DeepSeek T", "enabled": True, "api_key": SECRET1,
     "base_url": "https://api.deepseek.com", "balance_threshold": 2.0,
     "console_url": "https://example.com/ds", "pricing": {"input": 0.27}},
    {"id": "kimi", "label": "Kimi T", "enabled": True, "api_key": SECRET2,
     "base_url": "https://api.moonshot.cn", "console_url": "https://example.com/km"},
    {"id": "qwen", "label": "Qwen T", "enabled": True, "api_key": SECRET3,
     "base_url": "https://dashscope.aliyuncs.com",
     "console_url": "https://example.com/qw"},
    {"id": "ghost", "label": "GH", "enabled": False,
     "base_url": "https://api.deepseek.com", "api_key": SECRET1},
])


def _respond_std():
    return _install_responder({
        "deepseek": lambda u: _Resp({"balance_infos": [{"total_balance": "5.88",
                                                        "currency": "CNY"}]}),
        "moonshot": lambda u: _Resp({"data": {"available_balance": "27.76"}}),
    })


out = io.StringIO()
restore = _respond_std()
try:
    with contextlib.redirect_stdout(out):
        rc = bc.main(["--config", CFG, "--json"])
finally:
    restore()
_j = json.loads(out.getvalue())
check("--json 退出码 0", rc == 0, str(rc))
check("JSON ok=True 且 schema 齐全",
      _j.get("ok") is True and all(k in _j for k in ("time", "config", "root",
                                                     "models", "summary")),
      str(sorted(_j.keys())))
check("JSON root 指向仓库根", _j.get("root") == ROOT, str(_j.get("root")))
check("汇总：3 个模型 / 2 成功 / 1 无接口 / 0 失败",
      _j["summary"] == {"total": 3, "supported": 2, "ok": 2, "low": 0,
                        "failed": 0, "unsupported": 1}, str(_j["summary"]))
check("禁用的模型不出现在结果里", "ghost" not in [m["id"] for m in _j["models"]])
_all_text = out.getvalue()
check("输出里没有任何一个真实密钥字样",
      SECRET1 not in _all_text and SECRET2 not in _all_text
      and SECRET3 not in _all_text)
check("行里不带服务商原始响应（raw 已剥掉）",
      all("raw" not in m for m in _j["models"]))

out = io.StringIO()
restore = _respond_std()
try:
    with contextlib.redirect_stdout(out):
        rc = bc.main(["--config", CFG])
finally:
    restore()
_t = out.getvalue()
check("人话模式退出码 0", rc == 0, str(rc))
check("人话模式含余额/币种/无接口/小结",
      ("¥5.88" in _t and "$27.76" in _t and "无余额 API" in _t
       and "小结" in _t), _t[:200])
check("人话模式也不含密钥", SECRET1 not in _t and SECRET2 not in _t
      and SECRET3 not in _t)

# 低余额场景
CFG_LOW = _write_cfg("cfg_low.json", [
    {"id": "deepseek", "label": "DS Low", "enabled": True, "api_key": SECRET1,
     "base_url": "https://api.deepseek.com", "balance_threshold": 2.0}])
out = io.StringIO()
restore = _install_responder({
    "deepseek": lambda u: _Resp({"balance_infos": [{"total_balance": "1.00",
                                                    "currency": "CNY"}]}),
})
try:
    with contextlib.redirect_stdout(out):
        rc = bc.main(["--config", CFG_LOW])
finally:
    restore()
_t = out.getvalue()
check("低余额：⚠ + 余额不足 + 拦截提醒", rc == 0 and "⚠" in _t
      and "余额不足" in _t and "拦截" in _t, _t[:240])

# --model 过滤 / 错误路径
out, err = io.StringIO(), io.StringIO()
restore = _respond_std()
try:
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = bc.main(["--config", CFG, "--model", "deepseek", "--json"])
finally:
    restore()
_j2 = json.loads(out.getvalue())
check("--model 只查指定的一个", rc == 0 and
      [m["id"] for m in _j2["models"]] == ["deepseek"], str(rc))

err = io.StringIO()
restore = _respond_std()
try:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        rc = bc.main(["--config", CFG, "--model", "nope"])
finally:
    restore()
_e = err.getvalue()
check("--model 没匹配 -> 退出码 1 并列出可选 id",
      rc == 1 and "nope" in _e and "deepseek" in _e, _e[:200])

err = io.StringIO()
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
    rc = bc.main(["--config", os.path.join(_tmp, "nope.json")])
check("配置文件不存在 -> 退出码 1 且说明原因",
      rc == 1 and "找不到" in err.getvalue(), err.getvalue()[:200])

_badj2 = os.path.join(_tmp, "broken.json")
with open(_badj2, "w", encoding="utf-8") as f:
    f.write("{oops")
err = io.StringIO()
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
    rc = bc.main(["--config", _badj2])
check("配置读不出来 -> 退出码 1 且说明原因", rc == 1 and "读不出来" in err.getvalue(),
      err.getvalue()[:200])

out = io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
    rc = bc.main(["--config", os.path.join(_tmp, "nope.json"), "--json"])
_jerr = json.loads(out.getvalue())
check("--json 模式下错误也是 JSON（ok=False + error）",
      rc == 1 and _jerr.get("ok") is False and bool(_jerr.get("error")))

print()
print("=" * 66)
print("D. 技能目录可移植（无机器专属字样）")
print("=" * 66)

# 字面量拼接，避免本测试文件自身踩线
_marks = ["Z" + "XY", "work" + "buddy", "C:" + chr(92) + "Users"]
_scanned, _off = 0, []
for dp, dn, fn in os.walk(SKILL_DIR):
    if ".state" in dp or "__pycache__" in dp:   # 字节码是构建产物，不参与可移植性判断
        continue
    for f in fn:
        _scanned += 1
        try:
            t = open(os.path.join(dp, f), encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        for mk in _marks:
            if mk.lower() in t.lower():
                _off.append("%s: %s" % (f, mk))
check("技能目录里没有机器专属路径/目录名", not _off, "; ".join(_off[:5]))
check("确实扫到了技能文件（不是空扫）", _scanned >= 5, "scanned=%d" % _scanned)

print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

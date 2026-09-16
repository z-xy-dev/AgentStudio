# -*- coding: utf-8 -*-
"""balance-checker 技能接入回归：技能自带测试 + 项目级断言。

A. 技能自带测试（tests/run_all.py，含 safety 40 项 + e2e 17 项）
B. 技能注册：三层加载 / source=builtin / 渐进披露 / Skill 工具能取到正文
C. 交付物齐全 + 语法
D. billing 修复钉死：非 200 绝不解析成 0 余额（防回归）
"""
import os
import py_compile
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import agent.tools as tools  # noqa: E402
from agent import billing as _billing  # noqa: E402
from agent.context import build_system_prompt, load_available_skills  # noqa: E402

SKILL_DIR = os.path.join(ROOT, "builtin_skills", "balance-checker")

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


CTX = {"project_dir": ROOT, "config": {}, "emit": None, "abort_check": None}

# ══════════════════════════════════════════════════════════════
print("=" * 66)
print("A. 技能自带测试（safety + e2e）")
print("=" * 66)
_runall = os.path.join(SKILL_DIR, "tests", "run_all.py")
_p = subprocess.run([sys.executable, _runall], capture_output=True,
                    encoding="utf-8", errors="replace", timeout=300)
_out = (_p.stdout or "") + "\n" + (_p.stderr or "")
_m = re.search(r"总计\s*[:：]\s*(\d+)\s*通过\s*/\s*(\d+)\s*失败", _out)
check("技能自带测试全部通过",
      _p.returncode == 0 and _m and int(_m.group(2)) == 0,
      _out[-500:] if (_p.returncode != 0 or not _m) else "")
if _m:
    print("    （并入统计：%s）" % _m.group(0))
    _ok += int(_m.group(1))
    _bad += int(_m.group(2))

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("B. 技能注册与渐进披露")
print("=" * 66)
_sk = load_available_skills(ROOT).get("balance-checker", {})
check("技能能被加载且 source=builtin", _sk.get("source") == "builtin",
      str(_sk.get("source")))
check("技能有中文名", bool(_sk.get("name")), str(_sk.get("name")))
check("技能有 description（含余额关键词）",
      bool(_sk.get("description")) and "余额" in (_sk.get("description") or ""))

_prompt = build_system_prompt(ROOT, {})
check("system prompt 列出技能 id", "balance-checker" in _prompt)
check("正文没混进 prompt（脚本路径只存在于正文）",
      "scripts" + "/balance_checker.py" not in _prompt)
check("正文结束标记没混进 prompt", "end of skill" not in _prompt,
      next((l[:120] for l in _prompt.splitlines() if "end of skill" in l), "(prompt 里本来就有 ═══ 分隔线，断言不能用宽字符)"))

_r0, _ = tools.execute("Skill", {}, CTX)
check("不带参数时清单里有 balance-checker", "balance-checker" in _r0, _r0[:200])
_r1, _ = tools.execute("Skill", {"name": "balance-checker"}, CTX)
check("Skill 工具返回正文头", "═══ Skill:" in _r1)
check("正文带技能目录（模型跑脚本靠它定位）", "技能目录：" in _r1)
check("正文含脚本名", "balance_checker.py" in _r1)
check("正文长度 > 1000（整份加载）", len(_r1) > 1000, str(len(_r1)))

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("C. 交付物齐全 + 语法")
print("=" * 66)
for rel in ("SKILL.md", os.path.join("scripts", "balance_checker.py"),
            os.path.join("tests", "run_all.py"),
            os.path.join("tests", "test_safety.py"),
            os.path.join("tests", "test_e2e.py")):
    check("存在 %s" % rel, os.path.isfile(os.path.join(SKILL_DIR, rel)))
for f in (os.path.join("scripts", "balance_checker.py"),
          os.path.join("tests", "run_all.py"),
          os.path.join("tests", "test_safety.py"),
          os.path.join("tests", "test_e2e.py")):
    try:
        import tempfile
        _pyc = os.path.join(tempfile.mkdtemp(prefix="bc_pyc_"),
                            os.path.basename(f) + ".pyc")
        py_compile.compile(os.path.join(SKILL_DIR, f), cfile=_pyc, doraise=True)
        check("语法 OK %s" % f, True)
    except Exception as e:
        check("语法 OK %s" % f, False, str(e))

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("D. billing 修复钉死：非 200 不解析成 0 余额")
print("=" * 66)


class _Resp500(object):
    status_code = 500
    content = b'{"error": "internal"}'

    @staticmethod
    def json():
        return {"error": "internal"}


def _trap(*a, **k):
    raise AssertionError("回归测试不允许真实网络请求")


_orig_get = _billing.requests.get
try:
    _billing.requests.get = _trap
    _billing.requests.get = lambda *a, **k: _Resp500()
    r = _billing.query_balance({"base_url": "https://api.deepseek.com",
                                "api_key": "unused-key"})
    check("HTTP 500 -> ok=False 且 error=HTTP 500",
          r.get("ok") is False and r.get("error") == "HTTP 500", str(r))
    r = _billing.query_balance({"base_url": "https://api.openai.com",
                                "api_key": "unused-key"})
    check("无接口模型不受影响（supported=False）", r.get("supported") is False)
finally:
    _billing.requests.get = _orig_get

# 真实配置的结构冒烟（不联网、不打印内容）：仅当本机存在 config.json 才做
_real_cfg = os.path.join(ROOT, "config.json")
if os.path.isfile(_real_cfg):
    _script = os.path.join(SKILL_DIR, "scripts", "balance_checker.py")
    _p2 = subprocess.run([sys.executable, _script, "--config", _real_cfg,
                          "--model", "no-such-id-xyz"],
                         capture_output=True, encoding="utf-8",
                         errors="replace", timeout=60, cwd=ROOT)
    _msg = (_p2.stdout or "") + (_p2.stderr or "")
    check("真实 config 结构可解析（--model 未命中 -> 退出 1 且列出可选 id）",
          _p2.returncode == 1 and "no-such-id-xyz" in _msg and "deepseek" in _msg,
          _msg[:200])
else:
    print("  [skip] 本机没有 config.json，跳过真实配置结构冒烟")

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("E. 自定义余额接口：balance_url / balance_path / balance_currency")
print("=" * 66)


class _Resp200(object):
    def __init__(self, payload):
        self.status_code = 200
        self.content = b"x"
        self._p = payload

    def json(self):
        return self._p


_by_url = {}


def _fake_get(url, headers=None, timeout=None, proxies=None):
    for u, payload in _by_url.items():
        if url == u:
            return _Resp200(payload)
    raise AssertionError("意外的请求地址: %s" % url)


try:
    _billing.requests.get = _fake_get

    # 1. _detect：填了 balance_url 就按 custom 处理（哪怕没有 api_key 也能查）
    spec = _billing._detect({"balance_url": "http://x/y"})
    check("balance_url -> custom 规格", spec and spec["kind"] == "custom", str(spec))
    check("custom 无 key 也可用（空 headers）", spec["headers"] == {})

    # 2. 认证：默认 Bearer；balance_auth="none" 则不带
    spec = _billing._detect({"balance_url": "http://x/y", "api_key": "kk"})
    check("custom + key 默认 Bearer", spec["headers"].get("Authorization") == "Bearer kk")
    spec = _billing._detect({"balance_url": "http://x/y", "api_key": "kk",
                             "balance_auth": "none"})
    check("balance_auth=none 不带 Authorization", spec["headers"] == {})

    # 3. 自定义优先于内置识别（用户显式配置说了算）
    spec = _billing._detect({"base_url": "https://api.deepseek.com/v1",
                             "api_key": "kk", "balance_url": "http://mine/bal"})
    check("balance_url 优先于内置 deepseek 识别",
          spec["kind"] == "custom" and spec["url"] == "http://mine/bal")

    # 4. 路径取值：点分 + 数组下标 + 字符串余额（去货币符号/千分位）
    _by_url["http://a/kimi-style"] = {"data": {"available_balance": "27.76"}}
    r = _billing.query_balance({"balance_url": "http://a/kimi-style",
                                "balance_path": "data.available_balance",
                                "balance_currency": "USD"})
    check("点路径取嵌套字段", r.get("ok") and r.get("balance") == 27.76
          and r.get("currency") == "USD", str(r))

    _by_url["http://a/ds-style"] = {"balance_infos": [{"total_balance": "¥1,234.50",
                                                       "currency": "CNY"}]}
    r = _billing.query_balance({"balance_url": "http://a/ds-style",
                                "balance_path": "balance_infos.0.total_balance"})
    check("数组下标路径 + 字符串清洗", r.get("ok") and r.get("balance") == 1234.5,
          str(r))

    _by_url["http://a/bare"] = 42.5
    r = _billing.query_balance({"balance_url": "http://a/bare"})
    check("path 留空且响应就是数字", r.get("ok") and r.get("balance") == 42.5, str(r))

    # 5. 货币默认 CNY
    _by_url["http://a/def"] = {"bal": 9}
    r = _billing.query_balance({"balance_url": "http://a/def", "balance_path": "bal"})
    check("balance_currency 缺省为 CNY", r.get("ok") and r.get("currency") == "CNY",
          str(r))

    # 6. 路径错误 -> ok=False 且 error 可读（绝不炸、绝不 0 余额）
    _by_url["http://a/bad"] = {"nope": 1}
    r = _billing.query_balance({"balance_url": "http://a/bad",
                                "balance_path": "data.available_balance"})
    check("路径不命中 -> ok=False 带原因", r.get("ok") is False
          and "parse:" in (r.get("error") or ""), str(r))

    # 7. 响应不是数字 -> 报错而不是 0
    _by_url["http://a/str"] = {"bal": "很多钱"}
    r = _billing.query_balance({"balance_url": "http://a/str", "balance_path": "bal"})
    check("非数字余额 -> ok=False", r.get("ok") is False
          and "parse:" in (r.get("error") or ""), str(r))

    # 8. 缓存键带 URL：同 key 的两个不同自定义接口互不串缓存
    _by_url["http://a/one"] = {"bal": 1}
    _by_url["http://a/two"] = {"bal": 2}
    ma = {"balance_url": "http://a/one", "balance_path": "bal", "api_key": "same"}
    mb = {"balance_url": "http://a/two", "balance_path": "bal", "api_key": "same"}
    ra = _billing.query_balance_cached(ma)
    rb = _billing.query_balance_cached(mb)
    check("缓存键含 URL（同 key 不同端点不串）",
          ra.get("balance") == 1 and rb.get("balance") == 2, "%s / %s" % (ra, rb))

    # 9. query_all_balances 透传自定义字段（skill 脚本无需改动即可用）
    _cfg = {"models": [
        {"id": "c1", "label": "自定义", "enabled": True,
         "balance_url": "http://a/kimi-style", "balance_path": "data.available_balance",
         "balance_currency": "USD", "balance_threshold": 10},
    ]}
    rows = _billing.query_all_balances(_cfg)
    check("query_all_balances 支持自定义接口",
          rows and rows[0].get("balance") == 27.76 and rows[0].get("ok") is True,
          str(rows))

    # 10. 认证方式：raw（裸 key，智谱风格）/ none（Cookie 等放附加头）
    spec = _billing._detect({"balance_url": "http://a/q", "api_key": "kk",
                             "balance_auth": "raw"})
    check("balance_auth=raw 发裸 key（无 Bearer 前缀）",
          spec["headers"].get("Authorization") == "kk", str(spec))
    spec = _billing._detect({"balance_url": "http://a/q", "api_key": "kk",
                             "balance_auth": "none",
                             "balance_headers": {"Cookie": "serviceToken=x; userId=1"}})
    check("auth=none 不带 Authorization 且附加头透传",
          "Authorization" not in spec["headers"]
          and spec["headers"].get("Cookie") == "serviceToken=x; userId=1", str(spec))

    # 11. balance_headers：dict / JSON 字符串 / {{api_key}} 占位符 / 非法内容
    spec = _billing._detect({"balance_url": "http://a/q", "api_key": "kk",
                             "balance_auth": "none",
                             "balance_headers": {"x-api-key": "{{api_key}}"}})
    check("dict 附加头 + {{api_key}} 占位符替换",
          spec["headers"].get("x-api-key") == "kk", str(spec))
    spec = _billing._detect({"balance_url": "http://a/q", "api_key": "kk",
                             "balance_auth": "none",
                             "balance_headers": '{"x-api-key": "{{api_key}}"}'})
    check("JSON 字符串附加头同样生效",
          spec["headers"].get("x-api-key") == "kk", str(spec))
    spec = _billing._detect({"balance_url": "http://a/q", "api_key": "kk",
                             "balance_headers": "不是JSON"})
    check("非法附加头静默忽略（Bearer 默认照常）",
          spec["headers"].get("Authorization") == "Bearer kk", str(spec))

    # 12. 端到端：Claude Admin 风格（x-api-key 头）自定义接口可查出余额
    _anthropic_url = "https://api.anthropic.com/v1/organizations/credit_balance"
    _by_url[_anthropic_url] = {"available_credit": "45.23"}
    r = _billing.query_balance({
        "balance_url": _anthropic_url,
        "balance_path": "available_credit", "balance_currency": "USD",
        "balance_auth": "none",
        "balance_headers": {"x-api-key": "sk-ant-admin-xxx",
                            "anthropic-version": "2023-06-01"}})
    check("Claude Admin 风格附加头端到端",
          r.get("ok") and r.get("balance") == 45.23 and r.get("currency") == "USD",
          str(r))
finally:
    _billing.requests.get = _orig_get

print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

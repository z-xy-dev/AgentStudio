# -*- coding: utf-8 -*-
"""thinking 档模型的"提示链路"必须通，且**绝不能替用户换模型**。

背景（2026-09-18 线上诊断）：
  用户选了默认模型 DeepSeek V4.1-Flash，它是推理(thinking)档，要求把上一轮
  的 reasoning_content 原样回传，本版本不支持 → 新会话第一轮就失败。
  当时的错误提示还"贴心地"推荐了另一个同样不可用的模型，等于把用户推向
  另一个坑。用户明确要求：**用户用啥就用啥，别乱降级别人的模型**。

本测试守住两条线：
  A. 提示链路真的通到了 /api/config（前端据此画警示），且只读不改配置；
  B. 任何地方都不许因为 reasoning_blocked 去改 active_model_id / 模型定义。
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import providers as P

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


print("== 1. is_reasoning_blocked 别名可用且只读 ==")
check("别名指向同一实现", P.is_reasoning_blocked is P.reasoning_blocked)
P._REASONING_BLOCKED.clear()
check("未登记 → False", P.is_reasoning_blocked("deepseek-flash") is False)
P._REASONING_BLOCKED.add("deepseek-flash")
check("登记后 → True", P.is_reasoning_blocked("deepseek-flash") is True)
check("大小写不敏感", P.is_reasoning_blocked("DeepSeek-Flash") is True)
check("其它模型不受影响", P.is_reasoning_blocked("glm-4.5-flash") is False)
check("None 不炸", P.is_reasoning_blocked(None) is False)
P._REASONING_BLOCKED.clear()

print()
print("== 2. /api/config 真的把 blocked 标记下发（前端据此画 ⚠️）==")
srv = "".join(io.open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))))
check("get_config 里读了 is_reasoning_blocked", "is_reasoning_blocked" in srv)
check("给命中的槽位打 reasoning_blocked 标记",
      'm["reasoning_blocked"] = True' in srv)
check("active 槽位命中时额外给顶层标记",
      'out["active_model_blocked"] = True' in srv)
check("整段包在 try/except 里（提示失败不能拖垮配置接口）",
      "except Exception:\n        pass\n    return jsonify(out)" in srv)

print()
print("== 3. 关键约束：绝不自动替换/降级用户的模型 ==")
# 3a. server.py 里不许出现"因为 blocked 所以改 active_model_id"的写法
_assign_re = re.compile(
    r"(active_model_id\s*=|config\[.active_model_id.\]\s*=|"
    r"merged\[.active_model_id.\]\s*=)", re.S)
_hits = []
for path in ("server.py", os.path.join("agent", "loop.py"),
             os.path.join("agent", "providers.py")):
    src = io.open(os.path.join(ROOT, path), encoding="utf-8").read()
    src = "".join(l.split("#", 1)[0] for l in src.splitlines(True))
    for m in _assign_re.finditer(src):
        # 只看赋值点附近 600 字符内是否提到 blocked，是则说明"因 blocked 而改"
        ctx = src[max(0, m.start() - 600):m.end() + 600]
        if "blocked" in ctx or "BLOCKED" in ctx:
            _hits.append(f"{path}: {ctx[-160:]!r}")
check("没有『因 reasoning_blocked 而改 active_model_id』的代码",
      not _hits, " | ".join(_hits)[:400])

# 3b. 前端同样不许自动改选择器/自动回退模型
for jsf in ("app.ui.js", "app.plan.js", "app.core.js", "app.events.js"):
    js = io.open(os.path.join(ROOT, "static", "js", jsf), encoding="utf-8").read()
    js_nc = "".join(l.split("//", 1)[0] for l in js.splitlines(True))
    bad = []
    for m in re.finditer(r"modelSelect\.value\s*=", js_nc):
        ctx = js_nc[max(0, m.start() - 500):m.end() + 500]
        if "modelBlocked" in ctx or "reasoning_blocked" in ctx:
            bad.append(jsf)
    if jsf == "app.ui.js":
        check("app.ui.js：模型下拉里处处有警示文案", "⚠️多轮不可用" in js)
        check("app.ui.js：提示条明确说明不会自动切换",
              "仅提示，不会自动切换" in js)
        check("app.ui.js：切模型仍走用户手动 onchange（无程序代点）",
              "el.modelSelect.onchange = async () =>" in js)
    check(f"{jsf}：没有『因 blocked 而改写选择器 value』的代码",
          not bad, str(bad))

print()
print("== 4. 错误文案本身（防再犯）==")
pv = io.open(os.path.join(ROOT, "agent", "providers.py"), encoding="utf-8").read()
_msg_m = re.search(r"该模型是推理\(thinking\)档.*?\)\s*\n", pv, re.S)
_msg = _msg_m.group(0) if _msg_m else ""
check("找到错误文案", bool(_msg))
check("文案不点名任何具体型号",
      not re.search(r"GLM|DeepSeek|Qwen|Claude|GPT", _msg), _msg[:160])
# ★ 2026-09-29 文案已升级（reasoning_content 回传已支持，报错原因变为"模型名
#   未进识别名单"），断言从绑死旧原句改为按语义判"可操作指引"：
#   必须给出出路（换非 thinking 档）且告诉用户可以重试，不绑死具体措辞。
check("文案给出可操作指引",
      ("非 thinking 档" in _msg and "重试" in _msg), _msg[:160])

print()
print("汇总: %d 通过, %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

"""推理模型 reasoning_content 要求的识别与提示 —— 单测。

背景：智谱 thinking 档（glm-4.6v-flash）在多轮里要求回传上一轮的
reasoning_content，否则 HTTP 400。本项目 loop.py 只把 thinking 事件透传给
前端、不留存到消息里，所以这类模型第 2 轮必然失败。
providers.py 现在把它识别成可读错误并记进黑名单。
"""
import os
import sys
import io
import re as _re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import providers as P

n_pass = n_fail = 0


def ck(name, cond, extra=""):
    global n_pass, n_fail
    if cond:
        n_pass += 1
        print("PASS " + name)
    else:
        n_fail += 1
        print("FAIL " + name + ("  " + str(extra) if extra else ""))


print("=== 1. 真错误样本必须被识别 ===")
# 实测拿到的原始响应体（智谱）
REAL = ('{"error":{"code":"1210","message":"The `reasoning_content` in the thinking '
        'mode must be passed back to the API."}}')
ck("识别智谱真实报错", P._is_reasoning_required_error(REAL))
ck("识别仅含 reasoning_content 的变体",
   P._is_reasoning_required_error("error: reasoning_content missing"))
ck("大小写不敏感",
   P._is_reasoning_required_error("REASONING_CONTENT MUST BE PASSED BACK"))

print()
print("=== 2. 无关错误绝不能误判（误判会让正常模型被劝退）===")
NOT_REASONING = [
    '{"error":{"message":"该模型当前访问量过大，请您稍后再试"}}',
    '{"error":{"message":"Invalid API key"}}',
    '{"error":{"message":"insufficient balance"}}',
    '{"error":{"message":"context length exceeded"}}',
    '{"error":{"message":"model not found"}}',
    'HTTP 429: Rate limited.',
    '{"error":{"message":"reasoning effort is not supported"}}',   # 提到 reasoning 但非回传要求
    '',
    None,
]
for s in NOT_REASONING:
    ck("不误判: %r" % (str(s)[:46]), not P._is_reasoning_required_error(s))

print()
print("=== 3. 黑名单记录与查询 ===")
P._REASONING_BLOCKED.clear()
ck("初始为空", not P.reasoning_blocked("glm-4.6v-flash"))
P._REASONING_BLOCKED.add("glm-4.6v-flash")
ck("登记后可查到", P.reasoning_blocked("glm-4.6v-flash"))
ck("大小写不敏感查询", P.reasoning_blocked("GLM-4.6V-Flash"))
ck("未登记的查不到", not P.reasoning_blocked("glm-4.5-flash"))
ck("None 不炸", not P.reasoning_blocked(None))
P._REASONING_BLOCKED.clear()

print()
print("=== 4. 错误分支真的接进 _stream_openai（而非只定义了没用）===")
src_all = io.open(os.path.join(ROOT, "agent", "providers.py"), encoding="utf-8").read()
# 只取"会被用户看到的字符串字面量"来断言——注释里提到历史教训是允许的
# （那正是把坑记下来的地方），但**不能出现在报错文案里**。
_STR_RE = _re.compile(r'"(?:[^"\\]|\\.)*"')


def _user_visible_strings(text):
    """抽出 py 源码里的字符串字面量（近似），并剔除纯注释行。"""
    out = []
    for line in text.splitlines():
        s = line.split("#", 1)[0]
        out.extend(_STR_RE.findall(s))
    return "\n".join(out)


src = _user_visible_strings(src_all)
ck("_stream_openai 里调用了识别函数",
   "_is_reasoning_required_error(_body)" in src_all)
ck("识别命中时会登记黑名单", "_REASONING_BLOCKED.add(_m)" in src_all)
# 文案只讲原因、把选择权交回用户；**不再推荐任何具体模型名**。
# 历史教训：曾写死推荐 "DeepSeek V4.1-Flash"，而它自己就是 thinking 档，
# 等于把用户推向另一个必然失败的模型。
ck("错误文案不再写死具体模型推荐（防推错档）",
   "GLM-4.5-Flash" not in src and "DeepSeek V4.1-Flash" not in src
   and "GLM-4.7-Flash" not in src and "GLM-4.6V-Flash" not in src)
ck("错误文案不再出现「例如 / 建议改用」这类推荐句式",
   "例如" not in src and "建议改用" not in src)
# ★ 2026-09-29 修：下面两条原本硬编码 3e81a4e 之前的**旧文案**
#   （"请在模型选择器里换一个非 thinking 档的模型后重试"），
#   文案演进后断言没跟上 → 恒红且从未生效过（守卫虚设）。
#   改为按**语义**校验：只要还表达"非 thinking 档 + 可重试"就通过，
#   以后措辞再改也不会失效。
ck("错误文案给出可操作指引（让用户自己换模型）",
   "非 thinking" in src and "重试" in src)
# 旧文案"当前版本尚未支持（多轮对话会必然失败）"只讲结论不讲原因，
# 等于让用户无从下手。断言名就是"不再…"，判据却写成 in —— 判据写反了。
ck("旧文案「尚未支持」已被替换（新文案讲清原因）",
   "尚未支持" not in src)
ck("新文案讲清了为什么没带上（提到被剥离/识别名单）",
   ("剥离" in src) or ("识别名单" in src))

print()
print("=== 5. 429 退避仍然存在（免费档高频限流靠它）===")
ck("_429_RETRY_DELAY 已定义", hasattr(P, "_429_RETRY_DELAY"))
# ⚠️ 别绑死具体写法：2026-09-19 在 429 分支里加了"先 yield 通知再 sleep"，
#    旧断言 `"time.sleep(_429_RETRY_DELAY * (attempt + 1))" in src_all` 因此失效。
#    断言应描述**行为不变量**：429 分支里既有按次数递增的退避等待，又有重试。
_429_seg = src_all[src_all.find("status_code == 429"):] if "status_code == 429" in src_all else ""
_429_seg = _429_seg[:_429_seg.find("status_code != 200")] if "status_code != 200" in _429_seg else _429_seg
ck("429 有退避重试",
   "_429_RETRY_DELAY" in _429_seg and "sleep" in _429_seg and "attempt" in _429_seg)
ck("429 重试前会告知用户（不是静默等待）",
   "notice" in _429_seg)
ck("_STREAM_MAX_RETRIES >= 2", getattr(P, "_STREAM_MAX_RETRIES", 0) >= 2)

print()
print("=== 6. 免费档模型配置完整性 ===")
import json
cfg = json.load(io.open(os.path.join(ROOT, "config.json"), encoding="utf-8-sig"))
by_id = {m["id"]: m for m in cfg["models"]}
for mid in ["glm47-flash", "glm46v-flash", "glm45-air",
            "groq-gptoss", "groq-qwen"]:
    m = by_id.get(mid)
    ck("存在模型 " + mid, m is not None)
    if m:
        p = m.get("pricing") or {}
        ck("  %s 有 pricing(input/output/unit)" % mid,
           "input" in p and "output" in p and "unit" in p)
        ck("  %s 币种为 USD" % mid, str(p.get("currency")).upper() == "USD")
        ck("  %s 有 base_url 与 model" % mid, bool(m.get("base_url")) and bool(m.get("model")))

# 免费档必须真的是 0 价（否则「免费」标签是假的）
for mid in ["glm47-flash", "glm46v-flash", "glm4.5-flash"]:
    m = by_id.get(mid)
    if m:
        p = m["pricing"]
        ck("%s 单价确实为 0（免费标签属实）" % mid, p["input"] == 0 and p["output"] == 0)

# GLM-4.5-Air 不是免费的，不能标成 0
m = by_id.get("glm45-air")
if m:
    ck("glm45-air 未被误标为免费", not (m["pricing"]["input"] == 0 and m["pricing"]["output"] == 0),
       m["pricing"])

print()
print("=== 7. 需要代理的模型必须带 proxy（否则国内直连不通）===")
for mid in ["groq-gptoss", "groq-gptoss-20b", "groq-qwen"]:
    m = by_id.get(mid)
    if m:
        ck("%s 配了 proxy" % mid, bool(m.get("proxy")), m.get("proxy"))
# 国内档不能带代理（带了反而绕远）
for mid in ["glm47-flash", "glm46v-flash", "glm45-air", "glm4.5-flash"]:
    m = by_id.get(mid)
    if m:
        ck("%s 不该配 proxy（国内直连）" % mid, not m.get("proxy"))

print()
print("=== 8. 免费档的多轮可用性必须写清楚（实测结论，防止被当主力推荐）===")
# 实测（2026-09-16，两轮对话 42 记忆测试）：
#   glm-4.7-flash  -> 第2轮 HTTP 400 reasoning_content 必须回传 => 多轮不可用
#   glm-4.6v-flash -> 同上                                  => 多轮不可用
#   glm-4.5-flash  -> 第2轮正常                              => 可用
#   glm-4.5-air    -> 第2轮正确答出 42                        => 可用
# 免费 != 能当主力。note 里必须写明，否则用户跑多轮才踩坑。
MULTI_TURN_BROKEN = ["glm47-flash", "glm46v-flash"]
MULTI_TURN_OK = ["glm4.5-flash", "glm45-air"]
for mid in MULTI_TURN_BROKEN:
    m = by_id.get(mid)
    if m:
        note = m.get("note") or ""
        ck("%s 的 note 明确标注多轮不可用" % mid,
           "多轮" in note and ("不可用" in note or "400" in note), note[:80])
for mid in MULTI_TURN_OK:
    m = by_id.get(mid)
    if m:
        note = m.get("note") or ""
        ck("%s 的 note 说明多轮正常" % mid, "多轮" in note and "正常" in note, note[:80])

# 错误提示不能把 thinking 档当成替代方案推荐（曾经的真 bug：
# 提示里推荐 glm-4.7-flash，而它自己就是多轮不可用的那一类）
_msg = None
try:
    src = io.open(os.path.join(ROOT, "agent", "providers.py"), encoding="utf-8").read()
    import re as _re
    mm = _re.search(r"该模型是推理\(thinking\)档.*?\)\s*\n", src, _re.S)
    _msg = mm.group(0) if mm else None
except Exception:
    pass
if _msg:
    ck("错误提示不把 GLM-4.7-Flash 当推荐替代",
       not _re.search(r"例如[^。]*GLM-4\.7-Flash", _msg), _msg[:200])
    # 反向用例：文案已简化到"只讲原因 + 让用户自选"，不应再点名任何型号
    # （点名本身就是隐性推荐，且型号盘点随时变）。
    ck("错误提示不点名任何具体型号（含 4.7 / 4.6V）",
       "4.7" not in _msg and "4.6V" not in _msg, _msg[:200])
    ck("错误提示讲清了失败原因（要求回传 reasoning_content）",
       "reasoning_content" in _msg, _msg[:200])

print()
print("=== 9. 国际档单价必须与官方一致（曾把收费档误标为免费）===")
# 2026-09-16 查证官方文档：
#   Groq  https://console.groq.com/docs/models
#     openai/gpt-oss-120b  $0.15/$0.60
#     openai/gpt-oss-20b   $0.075/$0.30
#     qwen/qwen3.8-27b     $0.80/$4.00   <- 原来被我误标成「免费」，会误导用户猛刷
EXPECT = {
    "groq-gptoss":     (0.15, 0.60),
    "groq-gptoss-20b": (0.075, 0.30),
    "groq-qwen":       (0.80, 4.00),
}
for mid, (i, o) in EXPECT.items():
    m = by_id.get(mid)
    if m:
        p = m["pricing"]
        ck("%s 单价 = $%s/$%s（官方价）" % (mid, i, o),
           abs(p["input"] - i) < 1e-9 and abs(p["output"] - o) < 1e-9, p)

# Groq 的档都不是「0 价免费」——它们是按量付费 + 免费额度
for mid in EXPECT:
    m = by_id.get(mid)
    if m:
        p = m["pricing"]
        ck("%s 未被误标为 0 价免费" % mid, bool(p["input"]) and bool(p["output"]), p)

# qwen3.8-27b 曾被我标成免费，且 note 必须写明它不是免费
m = by_id.get("groq-qwen")
if m:
    ck("groq-qwen 的 note 明确说明不是免费",
       "不是免费" in (m.get("note") or ""), (m.get("note") or "")[:80])

print()
print("=== 10. label 只放名字（不放价格 / 不放「免费」）===")
# 「免费额度」和「完全免费」是两回事，写进 label 会与倍率列打架
bad_price = [m["id"] for m in cfg["models"] if "$" in (m.get("label") or "")]
ck("没有任何 label 含价格符号 $", not bad_price, bad_price)
bad_free = [m["id"] for m in cfg["models"] if "免费" in (m.get("label") or "")]
ck("没有任何 label 含「免费」", not bad_free, bad_free)

print()
print("汇总: %d 通过, %d 失败" % (n_pass, n_fail))
sys.exit(1 if n_fail else 0)

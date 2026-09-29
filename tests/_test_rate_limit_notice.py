# -*- coding: utf-8 -*-
"""限流 / 临时故障必须主动告知用户 —— 回归测试

2026-09-19 用户原话：
  「我希望的是你出现限流啥情况你和我说啊不然我怎么知道怎么情况啊」

背景：日志里明明有
  [自动审查] app/server/src/routes/projects.ts 未产出报告:
  [CodeReview] 审查失败: HTTP 429: Rate limited. {"code":"1302",...您的账户已达到速率限制}
但界面上**一个字都没有**，用户只看到"怎么没审查结果"，无从判断该等一等
还是该去处理。更糟的是流式请求 429 时会静默重试 3 次（等 3s/6s），
界面完全不动，看起来就是卡死。

修法（本文件守护的行为）：
  1) providers 层：429 每次重试前 yield notice，讲清"第几次/等多久/为什么"；
                 重试耗尽后报错文案含可执行建议（换档位 / 降频率），
                 且从服务商 JSON 错误体里抠出人话，而不是抛一坨原始 JSON。
  2) loop 层：自动审查**部分失败也要提示**（原来只在全部失败时提示一次），
             且区分"被限流"与"真失败"，措辞不同。
  3) 工具层：CodeReview 识别 429，返回人话（"因服务商限流未能审查…稍后重试"）。
  4) 前端：notice 多行要能换行显示；限流类提示用暖色 + 状态栏同步"重试中"。

不碰真实网络：providers 部分用假 requests 桩；其余为源码级断言。
"""
import io
import json
import os
import re
import sys
import types
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_PROVIDERS_SRC = io.open(os.path.join(_ROOT, "agent", "providers.py"), encoding="utf-8").read()
_LOOP_SRC = io.open(os.path.join(_ROOT, "agent", "loop.py"), encoding="utf-8").read()
_GITOPS_SRC = io.open(os.path.join(_ROOT, "agent", "tools", "git_ops.py"), encoding="utf-8").read()
_EVENTS_SRC = io.open(os.path.join(_ROOT, "static", "js", "app.events.js"), encoding="utf-8").read()
_CSS_SRC = io.open(os.path.join(_ROOT, "static", "css", "app.css"), encoding="utf-8").read()


def _notice_case_src():
    """取 app.events.js 里**主对话流**的 `case 'notice':` 整段源码。

    ★★ 两个坑都在这里（2026-09-19 修）：
      1) 不能写死窗口长度（原来是 `find(...) + 2600`）——分支里加几行注释就把要找的
         代码挤出窗口，测试变成"红着但代码其实是对的"；
      2) 不能用 `find("case 'notice':")` ——文件里现在有**两处**（主对话 switch 与
         后台任务 switch），find 命中的是先出现的后台那条，那条没有状态栏重试逻辑
         → 假红。这里锚定主对话分支独有的 `_notices.push(ev.text)`，再回退到 case 开头，
         一直取到下一个 case。
    """
    k = _EVENTS_SRC.find("_notices.push(ev.text)")
    assert k >= 0, "未找到主对话 notice 分支（_notices.push(ev.text)）"
    i = _EVENTS_SRC.rfind("case 'notice':", 0, k)
    assert i >= 0, "未找到主对话的 case 'notice':"
    j = _EVENTS_SRC.find("\n    case '", i + 1)
    return _EVENTS_SRC[i:j if j > 0 else i + 4000]


def _notice_render_block():
    """取 `buildInner` 里渲染 `_notices` 的整段源码。

    ★ 同样是"别写死字符数窗口"的教训：这段里加了注释、把 _warn 抽成 _isWarn
      函数之后，原来 `find(...) + 900` 的窗口会把判正则挤出窗外 → 恒红假红。
      这里按**语义边界**截取：从渲染起点一直取到关闭 notice-list 的那句。
    """
    i = _EVENTS_SRC.find("msg._notices && msg._notices.length")
    assert i >= 0, "应找到渲染 _notices 的地方"
    # 语义边界：本段以 `h += '</div>';` 收尾（关闭 .notice-list）
    j = _EVENTS_SRC.find("h += '</div>';", i)
    return _EVENTS_SRC[i:j if j > 0 else i + 4000]


def _strip_comments_and_docstrings(src):
    """去掉注释与字符串字面量，避免断言命中注释里的反例说明。"""
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '#':
            while i < n and src[i] != '\n':
                i += 1
        elif src.startswith('"""', i) or src.startswith("'''", i):
            q = src[i:i + 3]
            i += 3
            while i < n and not src.startswith(q, i):
                i += 1
            i += 3
        elif c in '"\'':
            q = c
            i += 1
            while i < n and src[i] != q:
                if src[i] == '\\':
                    i += 1
                i += 1
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _extract_func(src, signature, max_len=8000):
    """按签名截出一个缩进块（Python 风格）。

    ⚠️ 踩过的坑（两次）：
      1) `_auto_code_review` 是**嵌套函数**：签名行因 `src.find` 从 `def`
         开始算，其相对缩进为 0，而函数体实际缩进是 8。所以**不能**用
         "签名行缩进"当基准，必须用**第一个非空体行的缩进**当基准。
      2) 只判"不缩进就停"会一路吞到文件末尾（实测吞了 952 行），
         再叠加 max_len 截断，目标代码反而被切掉。
    正确做法：取第一个非空体行的缩进 depth，遇到缩进 < depth 的行即停。
    """
    i = src.find(signature)
    if i < 0:
        raise AssertionError("未找到函数: " + signature)
    lines = src[i:].splitlines()
    head = lines[0]
    body = [head]
    depth = None
    for ln in lines[1:]:
        if not ln.strip():
            body.append(ln)
            continue
        ind = len(ln) - len(ln.lstrip())
        if depth is None:
            depth = ind          # 第一个非空体行 = 函数体深度
        elif ind < depth:
            break                # 回到函数体之外
        body.append(ln)
    txt = "\n".join(body)
    if len(txt) > max_len:
        txt = txt[:max_len]
    return txt


# ============================================================
# 1. providers 层：429 必须发通知
# ============================================================
class TestProvidersRateLimitNotice(unittest.TestCase):
    """核心：429 不能只有 sleep，必须有一条 notice 出去。"""

    def test_429_yields_notice_before_retry(self):
        """重试前必须 yield 一条 notice —— 否则界面在等待期间完全无信息。"""
        fn = _extract_func(_PROVIDERS_SRC, "def _stream_openai(")
        code = _strip_comments_and_docstrings(fn)
        assert 'status_code == 429' in code, "应保留对 429 的专门分支"
        # 429 分支里必须同时出现 yield 通知 与 sleep 等待
        seg = code[code.find('status_code == 429'):]
        seg = seg[:seg.find('status_code != 200')] if 'status_code != 200' in seg else seg[:1500]
        assert 'yield' in seg, "429 分支必须 yield 通知，不能静默重试"
        assert 'notice' in seg, "通知的 type 应为 notice（前端已支持该通道）"
        assert 'sleep' in seg, "重试前应有等待"

    def test_notice_comes_before_sleep(self):
        """先通知、再等待。反过来的话用户要先干等几秒才看到原因。"""
        fn = _extract_func(_PROVIDERS_SRC, "def _stream_openai(")
        code = _strip_comments_and_docstrings(fn)
        seg = code[code.find('status_code == 429'):]
        seg = seg[:seg.find('status_code != 200')] if 'status_code != 200' in seg else seg[:1500]
        pos_yield = seg.find('yield')
        pos_sleep = seg.find('sleep')
        assert pos_yield >= 0 and pos_sleep >= 0
        assert pos_yield < pos_sleep, "必须先 yield 通知再 time.sleep，否则用户白等"

    def test_anthropic_path_also_notices(self):
        """Anthropic 原生路径同样会 429，不能只有 OpenAI 路径被修。"""
        fn = _extract_func(_PROVIDERS_SRC, "def _stream_anthropic(")
        code = _strip_comments_and_docstrings(fn)
        assert 'status_code == 429' in code, "Anthropic 路径也需处理 429"
        seg = code[code.find('status_code == 429'):]
        assert 'notice' in seg, "Anthropic 429 分支也要发 notice"

    def test_error_mentions_actionable_advice(self):
        """重试耗尽的报错要给可执行建议，而不是只丢一句 Rate limited。

        ⚠️ 别绑死具体措辞：文案里的建议可能写成"换档位"、"调低频率"、
        "稍后重试"等任意形式。断言应描述**不变量** ——
        「① 明确不是本地故障 ② 给出用户能做的动作」，
        否则改一次文案就要改一次测试（本文件今天就因此红过一次）。
        """
        assert '_RATE_LIMIT_HINT' in _PROVIDERS_SRC
        m = re.search(r'_RATE_LIMIT_HINT = \((.*?)\)\n\n', _PROVIDERS_SRC, re.S)
        assert m, "应为多行字符串常量"
        hint = m.group(1)
        assert '不是本地故障' in hint, "要明确排除'本地坏了'的误解"
        # 可执行性：出现"可以/建议/稍后"等动作词，且提到恢复时间预期
        assert ('可以' in hint) or ('建议' in hint) or ('请' in hint), \
            "要给用户能执行的动作: " + hint
        assert ('恢复' in hint) or ('稍后' in hint) or ('等' in hint), \
            "要给出恢复时间的预期: " + hint

    def test_extract_api_message_parses_provider_json(self):
        """要从服务商 JSON 里抠出人话，别把整坨 JSON 甩给用户。"""
        assert 'def _extract_api_message(' in _PROVIDERS_SRC
        # 实跑：模拟 DeepSeek 的真实 429 错误体
        sys.path.insert(0, _ROOT)
        from agent import providers
        body = json.dumps({"error": {"code": "1302",
                                     "message": "您的账户已达到速率限制，请您控制请求频率"}},
                          ensure_ascii=False)
        got = providers._extract_api_message(body)
        assert "您的账户已达到速率限制" in got, got
        assert "1302" in got, "顺带带上 code 便于排查: " + got
        assert got.startswith('{') is False, "不该把原始 JSON 直接返回"

    def test_extract_api_message_survives_garbage(self):
        """非 JSON 的错误体不能抛异常 —— 报错路径里再抛错会吞掉真正的原因。"""
        sys.path.insert(0, _ROOT)
        from agent import providers
        for bad in ["", None, "<html>502 Bad Gateway</html>", '{"foo":1}']:
            got = providers._extract_api_message(bad)
            assert isinstance(got, str), repr(bad)

    def test_rate_limit_notice_content(self):
        """通知文案要含：第几次、共几次、等多久。"""
        sys.path.insert(0, _ROOT)
        from agent import providers
        txt = providers._rate_limit_notice("超出频率", 2, 3, 6)
        assert '2/3' in txt, txt
        assert '6' in txt, "要说明等待秒数: " + txt
        assert '超出频率' in txt, "要带上服务商给的原因"

    def test_rate_limit_error_content(self):
        """最终报错要说明已重试几次 + 原因 + 建议。"""
        sys.path.insert(0, _ROOT)
        from agent import providers
        body = json.dumps({"error": {"message": "rate limited"}})
        txt = providers._rate_limit_error(body, "https://api.deepseek.com/v1/chat/completions")
        assert '429' in txt
        assert 'api.deepseek.com' in txt, "要说清是哪个服务商被限流: " + txt
        assert 'rate limited' in txt
        assert ('重试' in txt)


# ============================================================
# 2. loop 层：自动审查部分失败也要说
# ============================================================
class TestAutoReviewReportsFailures(unittest.TestCase):

    def _fn(self):
        return _extract_func(_LOOP_SRC, "def _auto_code_review():", max_len=8000)

    def test_not_elif_only_all_failed(self):
        """关键回归：原来是 `if report_parts: ... elif failed: ...`，
        failed 只在【全部失败】时才走到。部分失败（4 个里 2 个被 429）
        完全无声 —— 这正是本次用户踩到的情形。"""
        code = _strip_comments_and_docstrings(self._fn())
        assert re.search(r'\n\s+if failed:', code), \
            "failed 提示必须是独立的 if（部分失败也要提示），不能挂在 elif 上"

    def test_rate_limited_is_distinguished(self):
        """限流和真失败要分开措辞 —— 前者等一等就好，后者要用户动手。

        ⚠️ 这里断言的是**源码原文**（含字符串字面量），不能先剥字符串：
        `'429'`、`'限流'` 本身就是字面量，剥掉就什么都测不到了。
        只有"找函数层级结构"这类断言才需要剥注释。
        """
        code = self._fn()
        assert 'rate_limited' in code, "需要单独计数限流文件数"
        assert '429' in code, "要按 429 / 限流 关键字识别"
        assert '限流' in code, "中文措辞也要有（用户看得懂的那个）"

    def test_rate_limit_notice_is_actionable(self):
        """限流提示必须说明：这是临时限制、不是代码问题、可以怎么办。"""
        src = self._fn()
        i = src.find('if rate_limited:')
        assert i >= 0, "应有 rate_limited 的分支"
        seg = src[i:i + 900]
        assert '限流' in seg, seg[:200]
        assert ('不是代码' in seg) or ('临时' in seg), \
            "要明确'不是你的代码有问题'，避免用户误以为审查发现严重问题: " + seg[:300]
        assert ('降低' in seg) or ('稍后' in seg) or ('重新' in seg), \
            "要给出下一步建议: " + seg[:300]

    def test_failed_files_named(self):
        """提示里要列出是哪几个文件没审成，用户才能自己决定要不要重跑。"""
        src = self._fn()
        assert 'failed_files' in src, "需要记录失败文件名"
        assert 'failed_files[:3]' in src or 'basename' in src, "要展示文件名（必要时截断）"

    def test_docstring_no_longer_claims_silent(self):
        """函数文档里曾写"失败静默"，与修复后的行为矛盾，必须同步更新。"""
        fn = self._fn()
        head = fn[:fn.find('"""', fn.find('"""') + 3) + 3] if fn.count('"""') >= 2 else fn[:600]
        assert '失败静默' not in head, "文档不该再声称失败静默"


# ============================================================
# 3. 工具层：CodeReview 识别限流
# ============================================================
class TestCodeReviewRateLimitWording(unittest.TestCase):

    def test_rate_limit_branch_exists(self):
        assert '因服务商限流' in _GITOPS_SRC, "CodeReview 需要专门的限流文案分支"

    def test_checks_429_markers(self):
        i = _GITOPS_SRC.find('因服务商限流')
        seg = _GITOPS_SRC[max(0, i - 500):i]
        assert '429' in seg, "要靠 429 关键字识别"
        assert '速率限制' in seg or 'Rate limited' in seg, "兼容中英文两种限流措辞"

    def test_no_raw_json_dumped_to_user(self):
        """限流时不能把 {"error":{"code":"1302"...}} 原样展示。"""
        i = _GITOPS_SRC.find('因服务商限流')
        seg = _GITOPS_SRC[i:i + 700]
        assert 'code' not in seg[:200] or 'error' not in seg[:200], \
            "限流文案里不该出现原始 JSON 字段名"


# ============================================================
# 4. 前端：notice 换行 + 限流高亮 + 状态栏同步
# ============================================================
class TestFrontendNoticeRendering(unittest.TestCase):

    def test_multiline_notice_wraps(self):
        """notice 是多行的（限流原因分行），CSS 必须 pre-wrap，
        否则会被压成一整行，"等多久/第几次"读不出来。"""
        i = _CSS_SRC.find('.notice-item {')
        assert i >= 0
        seg = _CSS_SRC[i:i + 600]
        assert 'pre-wrap' in seg, "notice-item 需要 white-space: pre-wrap"

    def test_warn_variant_style_exists(self):
        """限流类提示要有区分度，不能和普通信息提示长得一样。"""
        assert '.notice-item.notice-warn' in _CSS_SRC

    def test_frontend_detects_rate_limit(self):
        """前端要能识别限流文案并套用 warn 样式与图标。

        ⚠️ 注意有两处都跟 notice 有关：
          ① `case 'notice':` —— SSE 事件处理（存 _notices + 更新状态栏）
          ② `buildInner` 里渲染 `_notices` —— 决定每条提示的样式
        要分别定位，不能混为一谈。
        """
        i = _EVENTS_SRC.find("msg._notices && msg._notices.length")
        assert i >= 0, "应找到渲染 _notices 的地方"
        seg = _notice_render_block()
        assert '429' in seg or '限流' in seg, "渲染时要能识别限流文案: " + seg[:300]
        assert 'notice-warn' in seg, "命中的提示要加 warn class"

    def test_status_bar_shows_retrying(self):
        """光在气泡里写一行足够吗？不够——主状态栏也要显示"重试中"，
        否则状态栏还写着"模型思考中"，用户依旧以为卡死。"""
        seg = _notice_case_src()
        assert '重试中' in seg or '自动重试' in seg, "状态栏要同步重试状态: " + seg[:200]
        assert 'setStatus' in seg, "要真的调用 setStatus 更新"

    def test_status_bar_parses_retry_numbers(self):
        """状态栏应显示"第几次/共几次、约等多久"，从通知文案里解析出来。"""
        seg = _notice_case_src()
        assert '次重试' in seg, "要解析出重试次数"


# ============================================================
# 5. 反例：别拦过头 / 别把正常信息也标成限流
# ============================================================
class TestNoOverFlagging(unittest.TestCase):

    def test_normal_notice_not_marked_warn(self):
        """正常的"审查完成"提示不该被标成橙色告警 —— 别拦过头。"""
        seg = _notice_render_block()
        # ★ 语义定位：不去猜变量名（以前叫 `_warn`，抽成 `_isWarn` 函数后名字就变了），
        #   直接抓"这段里那个含『限流』的正则字面量"。名字怎么改都不会假红。
        # ★★ 必须先去掉 // 注释：注释里写了"告警类（限流/失败…）"，
        #    注释里的那个 `/` 会被当成正则字面量的边界，抓出 "取舍：告警类（限流"
        #    这种假模式 → 恒红。（实测踩过）
        code = "\n".join(l for l in seg.splitlines()
                         if not l.strip().startswith("//") and not l.strip().startswith("*"))
        m = re.search(r"/([^/\n]*限流[^/\n]*)/", code)
        assert m, "应有一个识别限流文案的判定正则: " + code[:300]
        pattern = m.group(1)
        rx = re.compile(pattern)
        assert not rx.search("🔍 自动代码审查完成：\n1. 建议把 X 改成 Y"), \
            "审查完成不该被判为告警"
        assert not rx.search("🔍 自动代码审查有 2 个文件未产出报告：a.ts"), \
            "普通失败也不是'限流'，不该套暖色"
        assert rx.search("⏳ 被服务商限流（第 1/3 次重试）"), \
            "真正的限流必须命中"
        assert rx.search("HTTP 429 限流：已自动重试 3 次"), \
            "429 必须命中"

    def test_review_failure_without_429_says_failed_not_rate_limited(self):
        """非限流的审查失败，不能误报成"被限流"。"""
        i = _GITOPS_SRC.find('因服务商限流')
        seg = _GITOPS_SRC[max(0, i - 460):i]
        # 判定条件必须是 429/限流 关键字，而不是"只要失败就算限流"
        assert 'if ' in seg and ('429' in seg), seg[-300:]


if __name__ == "__main__":
    unittest.main(verbosity=2)

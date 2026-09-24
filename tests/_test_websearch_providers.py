# -*- coding: utf-8 -*-
"""WebSearch 多后端适配器 —— 纯逻辑测试（不发真实网络请求）。

背景：主人要求"规划前先查业内最佳实践"，而开源 agent（Cline/Roo Code/OpenClaw）
默认都提供免 key 后端。故 _websearch 改成：免 key 默认 Bing RSS，
填了 Tavily/Brave key 自动切换，失败有兜底链。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS " + name)
    else:
        fail += 1
        print("  FAIL " + name + ((" -> " + str(extra)) if extra else ""))


from agent.tools import (_search_provider, _fmt_results, _parse_bing_rss,
                         _parse_ddg_html, _websearch)

print("== 1. provider 选择 ==")
check("无 key 时 auto → bing（免 key 开箱可用）", _search_provider({"provider": "auto", "api_key": ""}) == "bing")
check("有 key 时 auto → tavily", _search_provider({"provider": "auto", "api_key": "tvly-x"}) == "tavily")
check("缺 provider 字段也按 auto 处理", _search_provider({}) == "bing")
check("显式指定 bing 不被 key 覆盖", _search_provider({"provider": "bing", "api_key": "tvly-x"}) == "bing")
check("显式指定 brave 生效", _search_provider({"provider": "brave"}) == "brave")
check("大小写不敏感", _search_provider({"provider": "Tavily", "api_key": "k"}) == "tavily")

print("== 2. 结果格式化 ==")
txt = _fmt_results([{"title": "T", "url": "https://a.b", "content": "x" * 500}])
check("标题/链接/摘要三段", "- T" in txt and "https://a.b" in txt)
check("摘要截断到 400 字", len(txt.splitlines()[2].strip()) == 400)
check("空结果给提示", _fmt_results([]) == "[WebSearch] 无结果")

print("== 3. Bing RSS 解析 ==")
BING_XML = """<?xml version="1.0"?><rss><channel>
<item><title>Python 官网</title><link>https://python.org/</link>
<description><![CDATA[官方站点]]></description></item>
<item><title>下载</title><link>https://python.org/downloads/</link>
<description>下载页</description></item>
</channel></rss>"""
items = _parse_bing_rss(BING_XML)
check("解析出 2 条", len(items) == 2, items)
check("标题正确", items[0]["title"] == "Python 官网")
check("CDATA 摘要被剥离", items[0]["content"] == "官方站点")
check("第二条无 CDATA 也正常", items[1]["content"] == "下载页")

print("== 4. DuckDuckGo HTML 解析 ==")
DDG_HTML = """<html><body>
<a rel="nofollow" class="result__a" href="https://example.com/a">示例 A</a>
<a rel="nofollow" class="result__a" href="https://example.com/b">示例 B</a>
</body></html>"""
d = _parse_ddg_html(DDG_HTML)
check("解析出 2 条", len(d) == 2, d)
check("链接正确", d[0]["url"] == "https://example.com/a")
check("标题去标签", d[0]["title"] == "示例 A")
check("退化匹配兜底（无 result__a 类名时）",
      len(_parse_ddg_html('<a href="https://x.io/long">很长很长的标题文字</a>')) >= 1)

print("== 5. 兜底链与错误提示 ==")
res = _websearch("x", {"search": {"provider": "tavily", "api_key": ""}})
check("tavily 无 key 时给出明确提示而非崩溃", "未配置 api_key" in res, res)
# 用不存在的 provider 走错误分支（不依赖网络，测试稳定）
res2 = _websearch("x", {"search": {"provider": "no_such_provider"}})
check("全部后端失败时提示可填 key", "全部后端均失败" in res2 and "api_key" in res2, res2)
check("错误分支不抛出而是返回字符串", isinstance(res2, str) and res2.startswith("[WebSearch]"))


print("== 6. 额度展示（用量面板）==")
import io as _io
srv = "".join(_io.open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))))
from _appsrc import get_app_source
js = get_app_source()
css = _io.open(os.path.join(ROOT, "static", "css", "app.css"), encoding="utf-8").read()
check("后端有 /api/search/usage", "/api/search/usage" in srv and "api.tavily.com/usage" in srv)
check("额度接口带缓存（官方限流 10 次/10 分钟）", "_SEARCH_USAGE_CACHE" in srv and "_SEARCH_USAGE_TTL" in srv)
check("前端拉取额度", "fetchSearchQuota" in js and "/api/search/usage" in js)
check("用量面板渲染搜索额度行", "ub-row-search" in js and "剩 " in js)
check("额度样式齐备", ".ub-sub" in css)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

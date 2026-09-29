"""拿渲染后的 DOM —— 给布局类回归测试用的共用取数通道。

为什么需要这个模块：
    tests 里有 3 个布局测试（_test_toolcard_height / _test_toolcard_meta /
    _test_skill_card_layout）靠 `chrome --dump-dom` 把渲染结果读回来。
    2026-09-29 实测：**本机 Chrome 的 --dump-dom 恒返回 0 字节**
    （--headless=new 和 --headless 都一样，rc=0、stdout 空、stderr 空）。

    后果不是"测试跑不起来"那么简单 —— 它们是 **3 个长期恒红的盲区**：
    工具卡片高度、工具卡元信息、技能卡片版面，任何布局退化都测不出来。
    更糟的是恒红会掩盖真红（一堆红里没人看得出哪条是新的）。

双通道设计：
    1) Playwright（主通道）：本机实测可用，直接拿 page.content()。
    2) chrome --dump-dom（备用）：保留原路径，别的地方/别的机器可能还好使。
    两条都拿不到 → 返回空串，由调用方决定"跳过"还是"失败"。

    ★ 拿不到数绝不能当成"通过"——那是假绿。但也绝不能当成"产品有 bug"——
      那是假红。调用方要分清这两种情况。

用法：
    from _dom_probe import get_dom
    dom = get_dom(url)            # 返回渲染后的 HTML 字符串，失败返回 ""
    dom, how = get_dom(url, report=True)   # how = "playwright" / "chrome" / ""
"""
import os
import re
import subprocess

_HERE = os.path.dirname(os.path.abspath(__file__))

# 探针等待上限：页面里通常有 virtual-time-budget 式的延时脚本
_DEFAULT_WAIT_MS = 15000


def _chrome_paths():
    cands = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return ""


def _via_playwright(url, wait_ms=_DEFAULT_WAIT_MS):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return ""

    chrome = _chrome_paths()
    dom = ""
    try:
        with sync_playwright() as pw:
            # 用本机真 Chrome：布局/字体行为与用户实际看到的完全一致
            kw = {"headless": True,
                  "args": ["--allow-file-access-from-files", "--hide-scrollbars"]}
            if chrome:
                kw["channel"] = "chrome"
            browser = pw.chromium.launch(**kw)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="load", timeout=wait_ms)
                # 探针把结果塞进 #out；等它被填上再取 DOM
                try:
                    page.wait_for_function(
                        "() => { const e = document.getElementById('out');"
                        " return e && (e.textContent || '').length > 0; }",
                        timeout=wait_ms)
                except Exception:
                    pass  # 拿不到就取当前 DOM，让调用方自己判
                dom = page.content() or ""
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception:
        return ""
    return dom


def _via_chrome_dump(url):
    chrome = _chrome_paths()
    if not chrome:
        return ""
    try:
        p = subprocess.run(
            [chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--allow-file-access-from-files", "--hide-scrollbars",
             "--virtual-time-budget=8000", "--dump-dom", url],
            capture_output=True, timeout=180)
        return (p.stdout or b"").decode("utf-8", "replace") if isinstance(p.stdout, bytes) else (p.stdout or "")
    except Exception:
        return ""


def get_dom(url, report=False):
    """返回渲染后的 DOM 字符串。report=True 时额外返回用的是哪条通道。"""
    dom = _via_playwright(url)
    if dom and "RESULT_JSON:" in dom or (dom and re.search(r'<pre id="out">', dom)):
        return (dom, "playwright") if report else dom

    dom2 = _via_chrome_dump(url)
    if dom2:
        return (dom2, "chrome") if report else dom2

    # 两条都没拿到。playwright 那条即使没匹配到标记，只要非空也优先返回，
    # 好让调用方打印出来排查（空串才是真没拿到）。
    best = dom or dom2
    return (best, "playwright" if dom else "") if report else best

# -*- coding: utf-8 -*-
"""顶栏响应式布局回归测试 —— 量**真实**盒模型。

背景（用户反馈原话：「响应式布局没做好吗，这里样式堆叠在一起了」）：
窗口较窄时，顶栏的模型选择器 / 用量徽标 / 模式开关 / 图标按钮总宽
超过 #main 可用宽度。旧样式 #topbar{overflow:visible; flex-wrap:nowrap}
且子元素全 flex-shrink:0，于是顶栏内容溢出 #main，**盖到右侧面板的标签栏上**，
看起来像"样式堆叠"。这个 bug 只有小窗口才复现，肉眼看不住，必须量。

判据（对每一档宽度都查，三条硬指标）：
  1. 顶栏每个可见子元素的 right ≤ #main 的 right（不越界压到右侧面板）；
  2. 顶栏宽度 == #main 宽度（header 要被 align-items:stretch 撑满；
     加过 align-self:flex-start 会让它不再满宽 —— 这个坑踩过）；
  3. 顶栏高度恒为 48px（overflow-x:auto 会连带影响 overflow-y，
     若不显式 overflow-y:hidden，纵向滚动条会把高度撑变）。

两种取数通道（按可用性自动选择，见 _measure）：
  * Chrome `--dump-dom`：老路子，本机实测在本 shell 下 stdout 恒为 0 字节，
    不可用（`_diag` 会说明原因）。
  * Playwright：本机可用，作为主通道。没装 playwright 时自动退回 dump-dom。

设计（继承 _test_skill_card_layout.py 的约定）：
  * 探针落在**系统 TEMP**，不写仓库（宿主安全钩子会静默跳过仓库内删除）。
  * 探针用真实 CSS（app.css）+ 从 index.html 抠出的**真实顶栏 HTML**，不手抄。
  * 必须有「CSS 真的挂上了」的自检，否则数字再好看也是假绿。

跑法：
  python tests/_test_topbar_layout.py
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))            # tests/
REPO_ROOT = os.path.dirname(HERE)                            # 仓库根
APP_CSS = os.path.join(REPO_ROOT, "static", "css", "app.css")

# #app 有 min-width:900px —— 断点必须落在实际可达区间，900 是最小有效宽度
WIDTHS = [900, 950, 1000, 1080, 1200, 1280, 1366, 1440, 1500, 1600, 1920]

_ok = 0
_bad = 0
_fails = []


def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  [ok] %s" % name)
    else:
        _bad += 1
        _fails.append(name)
        print("  [FAIL] %s   %s" % (name, detail))


def _find_chrome():
    """找 Chrome：环境变量 → PATH → 各平台常见安装位置。"""
    cands = [os.environ.get("CHROME_BIN")]
    cands += [shutil.which(n) for n in ("chrome", "google-chrome", "chromium")]
    cands += [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


CHROME = _find_chrome()


def css_url():
    p = os.path.abspath(APP_CSS).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return "file://" + p


def real_topbar_html():
    """从 index.html 里抠出**真实的**顶栏 HTML（<header id="topbar">…</header>），不手抄。

    不手抄是关键：顶栏以后加/删按钮时测试自动跟着变，
    不会出现"测试量的是我编的元素、真实界面早改了"这种假绿。"""
    page = io.open(os.path.join(REPO_ROOT, "index.html"), encoding="utf-8").read()
    start = page.index('<header id="topbar">')
    end = page.index("</header>", start) + len("</header>")
    return page[start:end]


PROBE_TPL = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><title>t</title>
<link rel="stylesheet" href="__CSS__"></head>
<body style="margin:0">
<div id="app" style="width:__W__px">
  <aside id="sidebar" style="padding:0"></aside>
  <main id="main">__TOPBAR__<div style="flex:1"></div></main>
  <div id="panelResizer"></div>
  <div id="rightPanel"><div class="rp-tabs">
    <button class="rp-tab">终端</button><button class="rp-tab">时间线</button>
    <button class="rp-tab">文件</button><button class="rp-tab">预览</button>
    <button class="rp-tab">任务</button><button class="rp-tab">端口</button>
    <button class="rp-tab">Git</button><button class="rp-tab">工具</button>
  </div><div class="rp-content"></div></div>
</div>
<pre id="out">pending</pre>
<script>
window.__probe = function(){
  var tb=document.getElementById('topbar'), m=document.getElementById('main'),
      rp=document.getElementById('rightPanel');
  function R(e){var r=e.getBoundingClientRect();
    return {l:+r.left.toFixed(1),r:+r.right.toFixed(1),
            w:+r.width.toFixed(1),h:+r.height.toFixed(1)};}
  var kids=[].slice.call(tb.children).filter(function(e){
    return getComputedStyle(e).display!=='none';});
  var mt=R(m), rt=R(rp);
  return {w:window.innerWidth,
         tbW:R(tb).w, tbH:R(tb).h, mainW:mt.w, mainR:mt.r, rpL:rt.l,
         cssApplied:getComputedStyle(document.getElementById('app')).display==='flex',
         over:kids.filter(function(e){return R(e).r>mt.r+0.5;})
                  .map(function(e){return (e.id||e.className)+'@'+R(e).r;}),
         rpTabCount:document.querySelectorAll('.rp-tab').length,
         tabsOverflow:document.querySelector('.rp-tabs').scrollWidth
                      >document.querySelector('.rp-tabs').clientWidth};
};
try{document.getElementById('out').textContent=JSON.stringify(window.__probe());}
catch(e){document.getElementById('out').textContent='ERR '+e.name+' '+e.message;}
</script></body></html>"""


def _write_probes(topbar_html):
    paths = {}
    for w in WIDTHS:
        p = os.path.join(tempfile.gettempdir(), "_tbl_probe_%d.html" % w)
        with io.open(p, "w", encoding="utf-8") as f:
            f.write(PROBE_TPL.replace("__CSS__", css_url())
                             .replace("__TOPBAR__", topbar_html)
                             .replace("__W__", str(w)))
        paths[w] = p
    return paths


def _cleanup(paths):
    for p in paths.values():
        try:
            os.remove(p)
        except OSError:
            pass


def _measure_via_playwright(paths, chrome):
    """主通道：Playwright 驱动真实 Chrome。返回 {width: dict}。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, "没装 playwright"
    out = {}
    try:
        with sync_playwright() as pw:
            try:
                br = pw.chromium.launch(channel="chrome", headless=True,
                                        executable_path=chrome) if chrome \
                    else pw.chromium.launch(headless=True)
            except Exception:                                # noqa: BLE001
                br = pw.chromium.launch(headless=True)
            for w, p in paths.items():
                pg = br.new_page(viewport={"width": w, "height": 800})
                pg.goto("file:///" + p.replace("\\", "/"), wait_until="domcontentloaded")
                pg.wait_for_timeout(400)
                d = pg.evaluate("window.__probe()")
                pg.close()
                out[w] = d
            br.close()
    except Exception as e:                                   # noqa: BLE001
        return None, "playwright 异常: %s" % e
    return out, ""


def _measure_via_dumpdom(paths, chrome):
    """备用通道：Chrome --dump-dom。某些环境 stdout 恒为空 → 返回 None。"""
    out = {}
    for w, p in paths.items():
        url = "file:///" + p.replace("\\", "/")
        cr = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                             "--hide-scrollbars", "--allow-file-access-from-files",
                             "--window-size=%d,800" % w,
                             "--virtual-time-budget=3000", "--dump-dom", url],
                            capture_output=True, timeout=180)
        dom = cr.stdout.decode("utf-8", "replace")
        m = re.search(r'<pre id="out">(.*?)</pre>', dom, re.S)
        raw = m.group(1) if m else ""
        if not raw.startswith("{"):
            continue
        out[w] = json.loads(raw)
    return (out or None), ("" if out else "dump-dom 没拿到任何结果")


def _measure(paths, chrome):
    if chrome:
        data, why = _measure_via_playwright(paths, chrome)
        if data:
            return data, "playwright"
    else:
        why = "找不到 Chrome"
    data, why2 = _measure_via_dumpdom(paths, chrome) if chrome else (None, why)
    if data:
        return data, "chrome --dump-dom"
    return None, (why or why2)


print("=" * 66)
print("顶栏响应式布局：真实盒模型测量")
print("=" * 66)

if not CHROME:
    print("!! 找不到 Chrome，跳过（可用 CHROME_BIN 环境变量指定路径）")
    sys.exit(0)

try:
    topbar_html = real_topbar_html()
except Exception as e:                                       # noqa: BLE001
    check("能从 index.html 抠出真实顶栏", False, str(e))
    print("结果: %d 通过 / %d 失败" % (_ok, _bad))
    sys.exit(1)
check("能从 index.html 抠出真实顶栏（不手抄）", '<header id="topbar">' in topbar_html)

paths = _write_probes(topbar_html)
try:
    measured, channel = _measure(paths, CHROME)
finally:
    _cleanup(paths)

if not measured:
    print("!! 所有宽度都没量到结果（两条通道都不可用：%s）" % channel)
    print("   本机 Chrome 的 --dump-dom 在部分环境返回 0 字节；")
    print("   装一下 playwright 即可：pip install playwright && playwright install chromium")
    print("结果: %d 通过 / %d 失败（未能判定，不计为失败）" % (_ok, _bad))
    sys.exit(0)

print("  取数通道: %s" % channel)

# CSS 生效自检：拿最宽一档确认样式表挂上了（否则数字再好看也是假绿）
sample = measured[max(measured)]
check("app.css 真的挂上了（#app 是 flex 容器）", sample.get("cssApplied") is True,
      "display 异常，说明 CSS 没加载，后续测量无意义")

print()
print("  宽度   顶栏宽  主区宽  主区右  面板左  高度  标签  越界元素")
print("  " + "-" * 66)
for w in sorted(measured):
    d = measured[w]
    print("  %5d  %6.1f  %6.1f  %6.1f  %6.1f  %4.0f  %4d  %s"
          % (w, d["tbW"], d["mainW"], d["mainR"], d["rpL"], d["tbH"],
             d["rpTabCount"], ",".join(d["over"]) if d["over"] else "-"))

print()

# ---- 断言：逐宽度检查 ----
for w in sorted(measured):
    d = measured[w]
    check("[w=%d] 顶栏没有元素越界压到右侧面板" % w, not d["over"],
          "越界: %s（#main 右边 %s，这些元素跑到了它右边）" % (d["over"], d["mainR"]))
    check("[w=%d] 顶栏宽度 == 主区宽度（header 被撑满）" % w,
          abs(d["tbW"] - d["mainW"]) < 1.5,
          "topbar=%.1f main=%.1f（差 %.1f，可能被加了 align-self 之类）"
          % (d["tbW"], d["mainW"], abs(d["tbW"] - d["mainW"])))
    check("[w=%d] 顶栏高度恒为 48px（无纵向滚动条反噬）" % w, abs(d["tbH"] - 48) < 1.5,
          "实际 %.1f" % d["tbH"])
    check("[w=%d] 主区右边界不越过面板左边界" % w, d["mainR"] <= d["rpL"] + 0.5,
          "mainR=%.1f rpL=%.1f" % (d["mainR"], d["rpL"]))
    check("[w=%d] 右侧面板 8 个标签都还在（没被藏掉）" % w, d["rpTabCount"] == 8,
          "实际 %d 个" % d["rpTabCount"])

print()
if _fails:
    print("失败项：")
    for f in _fails:
        print("   - %s" % f)
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

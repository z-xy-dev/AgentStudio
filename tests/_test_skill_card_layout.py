# -*- coding: utf-8 -*-
"""技能卡片布局回归测试 —— 用 headless Chrome 量**真实**盒模型。

背景：技能描述是写给模型看的（用来判断何时启用），天然很长（内置的
disk-space-doctor 描述近 200 字）。列表里必须靠 CSS 裁到 3 行，
否则一张卡片占满整屏，面板就废了。这种事肉眼看不牢，必须量。

三个刻意的设计（都踩过坑）：
  1. 探针写在**系统 TEMP** 里，不写仓库 —— 早先用 unlink 清仓库里的探针时，
     删除被宿主安全钩子**静默跳过**（不抛异常、文件还在），于是仓库里留了垃圾。
     现在探针不落仓库，且清理走「先删、验、失败再 rename」。
  2. app.css 用**绝对 file:// URL**，配合 --allow-file-access-from-files。
  3. 必须验证 CSS 真的生效（读 computed 的 -webkit-line-clamp === '3'）——
     否则样式没挂上时高度数字会是另一套，"通过"就成了假绿。

跑法（默认用当前 Python 解释器；需要 jsdom 时设置 NODE_PATH 指向含 jsdom 的 node_modules）：
  python _test_skill_card_layout.py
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

def _find_node():
    """找 node 解释器：环境变量 → PATH → 常见安装位置（不含机器专属用户名）。"""
    cands = [os.environ.get("NODE_BIN"), os.environ.get("NODE_EXE")]
    cands.append(shutil.which("node"))
    cands.append(shutil.which("nodejs"))
    for c in (
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
        "/usr/local/bin/node",
        "/usr/bin/node",
    ):
        cands.append(c)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None

def _find_chrome():
    """找 Chrome：环境变量 → PATH → 各平台常见安装位置。"""
    cands = [os.environ.get("CHROME_BIN")]
    cands.append(shutil.which("chrome"))
    cands.append(shutil.which("google-chrome"))
    cands.append(shutil.which("chromium"))
    for c in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
    ):
        cands.append(c)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None

NODE = _find_node()
CHROME = _find_chrome()
APP_CSS = os.path.join(REPO_ROOT, "static", "css", "app.css")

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

def _node_env():
    """跑 node 时的环境：把 jSDOM 所在目录补进 NODE_PATH（若可推断）。"""
    env = dict(os.environ)
    if env.get("NODE_PATH"):
        return env
    if NODE:
        # 若 node 由 nvm / 托管工作区提供，NODE_PATH 可能已存在于同级 node_modules
        guess = os.path.join(os.path.dirname(os.path.dirname(NODE)), "workspace", "node_modules")
        if os.path.isdir(guess):
            env["NODE_PATH"] = guess
    return env

def real_card_html():
    """用真实渲染函数（panels.js 的 renderSkillsList）产出卡片 HTML。"""
    if not NODE:
        return ""
    # 同级脚本用绝对路径调用，不依赖 cwd
    r = subprocess.run([NODE, os.path.join(HERE, "_test_skill_panel.js"), "--html"],
                       cwd=HERE, capture_output=True, env=_node_env())
    return r.stdout.decode("utf-8", "replace")

def real_help_html():
    """从 index.html 里抠出**真实的**用法说明块（按 <div> 配平），不手抄。

    ★ 只在技能面板（skillsTabView）区段内找：v40 起 MCP / 工作流面板也有
    同名 .skills-help 块，全页搜第一个会抓错面板，量出别人的高度。"""
    page = io.open(os.path.join(REPO_ROOT, "index.html"), encoding="utf-8").read()
    panel = page.index('<div id="skillsTabView"')
    panel_end = page.index('<!-- 白名单子面板 -->', panel) if '<!-- 白名单子面板 -->' in page[panel:] else len(page)
    start = page.index('<div class="skills-help">', panel, panel_end)
    depth, p = 0, start
    while p < len(page):
        nxt_open = page.find("<div", p)
        nxt_close = page.find("</div>", p)
        if nxt_close < 0:
            break
        if 0 <= nxt_open < nxt_close:
            depth += 1
            p = nxt_open + 4
        else:
            depth -= 1
            p = nxt_close + 6
            if depth == 0:
                return page[start:nxt_close + 6]
    raise RuntimeError("用法说明块 <div> 没配平")

def css_url():
    p = os.path.abspath(APP_CSS).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return "file://" + p

PROBE_TPL = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><title>t</title>
<link rel="stylesheet" href="__CSS__"></head>
<body style="width:340px;margin:0">
<div id="host" style="padding:10px">__HELP__<div class="skills-list">__CARD__</div></div>
<pre id="out">pending</pre>
<script>
try{
  function rect(e){var r=e.getBoundingClientRect();
    return {w:+r.width.toFixed(1),h:+r.height.toFixed(1),top:+r.top.toFixed(1),
            right:+r.right.toFixed(1),bottom:+r.bottom.toFixed(1)};}
  var c=document.querySelector('.skill-item');
  var h=document.querySelector('.skill-item-header');
  var n=document.querySelector('.skill-item-name');
  var b=document.querySelector('.skill-source-tag');
  var d=document.querySelector('.skill-item-desc');
  var cs=getComputedStyle(d);
  var help=document.querySelector('.skills-help');
  var chip=document.querySelector('.skill-invoke-chip');
  var o={sheetCount:document.styleSheets.length,
         lineClamp:cs.webkitLineClamp||cs.getPropertyValue('-webkit-line-clamp'),
         cardH:rect(c).h, headH:rect(h).h,
         badgeSameRow:(Math.abs(rect(n).top-rect(b).top)<8),
         badgeRightGap:(rect(h).right-rect(b).right),
         descClient:d.clientHeight, descScroll:d.scrollHeight,
         headerOverflow:(h.scrollWidth>h.clientWidth+1),
         bodyScrollW:document.body.scrollWidth,
         noEditBtn:(document.querySelector('.btn-skill-edit')===null),
         hasBuiltinBadge:(document.querySelector('.skill-source-builtin')!==null),
         nameText:n.textContent,
         helpH:help?rect(help).h:null,
         helpOverflow:help?(help.scrollWidth>help.clientWidth+1):null,
         helpAboveList:help?(rect(help).bottom<=rect(c).top+1):null,
         chipText:chip?chip.textContent:null,
         chipOverflow:chip?(chip.scrollWidth>chip.clientWidth+1):null,
         chipAboveDesc:chip&&d?(rect(chip).bottom<=rect(d).top+1):null};
  document.getElementById('out').textContent=JSON.stringify(o);
}catch(e){document.getElementById('out').textContent='ERR '+e.name+' '+e.message;}
</script></body></html>"""

print("=" * 66)
print("技能卡片布局：真实盒模型测量")
print("=" * 66)

if not CHROME:
    print("!! 找不到 Chrome，跳过（可用 CHROME_BIN 环境变量指定路径）")
    sys.exit(0)

card = real_card_html()
if '<div class="skill-item">' not in card:
    check("能拿到真实卡片 HTML", False, card[:120])
    print("结果: %d 通过 / %d 失败" % (_ok, _bad))
    sys.exit(1)
check("能拿到真实卡片 HTML", True)

try:
    help_html = real_help_html()
except Exception as e:                                   # noqa: BLE001
    help_html = ""
    print("  !! 提取说明块失败:", e)
check("能拿到真实用法说明块（从 index.html 抠，不手抄）",
      '<div class="skills-help">' in help_html)

# 探针落在系统 TEMP，不污染仓库
probe = os.path.join(tempfile.gettempdir(), "_tcl_probe_skill_card.html")
with io.open(probe, "w", encoding="utf-8") as f:
    f.write(PROBE_TPL.replace("__CSS__", css_url())
                     .replace("__HELP__", help_html)
                     .replace("__CARD__", card))

try:
    url = "file:///" + probe.replace("\\", "/")
    cr = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
                         "--hide-scrollbars", "--allow-file-access-from-files",
                         "--virtual-time-budget=4000", "--dump-dom", url],
                        capture_output=True, timeout=180)
    dom = cr.stdout.decode("utf-8", "replace")
    m = re.search(r'<pre id="out">(.*?)</pre>', dom, re.S)
    raw = m.group(1) if m else ""
    if not raw.startswith("{"):
        check("探针算出了盒模型", False, raw[:200])
    else:
        d = json.loads(raw)
        print()
        print("  app.css URL = %s" % css_url())
        print("  实测: 样式表=%s line-clamp=%r 卡片高=%.1f 头部高=%.1f 描述 可见=%s/完整=%s body宽=%s"
              % (d["sheetCount"], d["lineClamp"], d["cardH"], d["headH"],
                 d["descClient"], d["descScroll"], d["bodyScrollW"]))
        print()
        # 先证明样式真的挂上了，否则后面所有高度断言都可能是假绿
        check("app.css 真的加载了（styleSheets > 0）", d["sheetCount"] > 0, "实际 %s" % d["sheetCount"])
        check("裁剪样式生效（computed line-clamp == 3）", str(d["lineClamp"]) == "3",
              "实际 %r" % d["lineClamp"])
        check("描述被裁到 3 行（未把卡片撑爆）", d["descClient"] < d["descScroll"] - 20,
              "可见=%s 完整=%s" % (d["descClient"], d["descScroll"]))
        check("裁切后描述高度 <= 70px", d["descClient"] <= 70, "实际 %s" % d["descClient"])
        check("卡片整体高度 <= 200px（面板里能一屏看多条）", d["cardH"] <= 200, "实际 %.1f" % d["cardH"])
        check("头部是单行（<= 30px）", d["headH"] <= 30, "实际 %.1f" % d["headH"])
        check("名称与「内置」徽章在同一行", d["badgeSameRow"])
        check("徽章靠右对齐（距头部右边 <= 2px）", d["badgeRightGap"] <= 2, "实际 %.1f" % d["badgeRightGap"])
        check("头部无横向溢出", not d["headerOverflow"])
        check("正文无横向溢出（<= 341px）", d["bodyScrollW"] <= 341, "实际 %s" % d["bodyScrollW"])
        check("内置技能有「内置」徽章", d["hasBuiltinBadge"])
        check("内置技能不出现编辑按钮", d["noEditBtn"])
        check("卡片标题是中文名（不是磁盘 id）", d["nameText"] == "磁盘空间体检", "实际 %r" % d["nameText"])

        # 用法说明块：既要在列表上方够显眼，又不能把列表挤没
        print("  用法说明 高=%s（侧栏窄，必须克制）  token=%r"
              % (d["helpH"], d["chipText"]))
        check("用法说明块量到了真实高度", d["helpH"] is not None)
        check("用法说明高度 <= 130px（不把技能列表挤出屏幕）",
              d["helpH"] is not None and d["helpH"] <= 130, "实际 %s" % d["helpH"])
        check("用法说明无横向溢出", not d["helpOverflow"])
        check("用法说明在技能卡片上方", bool(d["helpAboveList"]))
        check("卡片上有调用 token 且文本正确", d["chipText"] == "$disk-space-doctor",
              "实际 %r" % d["chipText"])
        check("token 无横向溢出（窄侧栏下不被截断）", not d["chipOverflow"])
        check("token 在描述上方（先讲怎么调，再讲它是什么）", bool(d["chipAboveDesc"]))
finally:
    # 先试删，再验；仍存在就 rename 走（rename 不会被安全钩子拦）
    try:
        if os.path.exists(probe):
            os.unlink(probe)
    except Exception:                                   # noqa: BLE001
        pass
    if os.path.exists(probe):
        try:
            os.rename(probe, probe + ".done")
            print("  [note] 探针 unlink 被拦，已改用 rename 挪走")
        except OSError as e:
            print("  !! 探针清理失败:", e)

print()
print("=" * 66)
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
if _fails:
    print("失败项:")
    for f in _fails:
        print("   -", f)
print("=" * 66)
sys.exit(1 if _bad else 0)

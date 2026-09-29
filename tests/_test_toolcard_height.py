#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""工具卡片高度回归测试（真实 CSS + 真实 renderTool，headless Chrome 量布局）。

背景（用户反馈"卡片太高，高度能不能就一行字的高度"）：
    .msg-bubble 为了正文换行设了 white-space: pre-wrap，这个属性会被子元素继承。
    renderTool 的模板是带缩进的多行字符串，标签之间的换行/空格因此被当成可见文本渲染，
    每张折叠状态的工具卡片凭空多出 4~6 行空白 → 实测 139px（应该是 ~33px）。
    同类多行模板 .think-block / .bubble-status-bar 也中招。

这个测试直接跑浏览器量真实盒模型，断言：
    1) 折叠态工具卡 ≤ 45px（回归时约 139px，必然抓到）
    2) 把 white-space 强行改回 pre-wrap 时卡片会被撑高（证明本测试对这种退化是敏感的）
    3) 展开态明显高于折叠态（折叠确实收起了内容）
    4) .tool-out 仍然保留 pre-wrap（JSON 缩进不能因为这次修复被吃掉）
    5) .think-body 仍然保留 pre-wrap；气泡状态栏/极简思考块也是单行高度

需要 Chrome（找不到就跳过，不算失败）。用法：python _test_toolcard_height.py

★ 临时文件位置（2026-09-19 改）：
    harness 页以前用 `dir=ROOT` 写在**项目根目录**，导致每跑一次测试根目录就多一个
    `_tc_xxxx.html` 残留（跑回归时冒出好几个，看着像忘删的调试文件）。
    现在写到 `tests/_tmp_toolcard/run_<pid>_<ts>/`（"运行容器"模式，见 _test_wechat_bridge.py）：
      · 退出时一次 rmtree 掉整个容器 —— 本机 Desktop 下"删目录"要 0.4~0.9 秒/次，
        一次删比多次删省得多（详见 CORE_MECHANISMS.md「测试脚本的清理性能」）；
      · `capture_output` 抓子进程输出时 atexit 可能跑不完 → 启动时回收超过 120 秒的旧容器。
    页面里用 `<base href="file:///项目根/">` 兜住 `static/css/app.css` 这类**相对路径**，
    所以 harness 不必待在根目录也能加载真实 CSS/JS。
"""
import atexit
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

# 本文件在 tests/ 下，仓库根是它的上一级
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# ---- 运行容器（避免往项目根目录扔临时文件）----
_SANDBOX_ROOT = os.path.join(HERE, "_tmp_toolcard")
_RUN_CONTAINER = None
_CONTAINER_CREATED = False
_STALE_AGE_SEC = 120        # 超过这个年龄的历史容器视为"上轮遗留"，顺手回收


def _reap_stale_containers(base):
    """回收上一次遗留下来的容器目录（只删"名字像容器 + 年龄够老"的）。"""
    try:
        names = os.listdir(base)
    except OSError:
        return
    now = time.time()
    for n in names:
        if not n.startswith("run_"):
            continue
        p = os.path.join(base, n)
        if not os.path.isdir(p):
            continue
        try:
            parts = n.split("_")
            if len(parts) < 3 or int(parts[2]) > now - _STALE_AGE_SEC:
                continue
            shutil.rmtree(p, ignore_errors=True)
        except (ValueError, OSError):
            continue


def _container():
    """本次运行专属容器；首次调用时创建，并注册退出清理。"""
    global _RUN_CONTAINER, _CONTAINER_CREATED
    if _RUN_CONTAINER is None:
        os.makedirs(_SANDBOX_ROOT, exist_ok=True)
        _reap_stale_containers(_SANDBOX_ROOT)
        _RUN_CONTAINER = os.path.join(
            _SANDBOX_ROOT, "run_%d_%d" % (os.getpid(), int(time.time())))
        os.makedirs(_RUN_CONTAINER, exist_ok=True)
        atexit.register(_cleanup_container)
        _CONTAINER_CREATED = True
    return _RUN_CONTAINER


def _cleanup_container():
    """一次删掉整个容器（失败不影响测试结果）。"""
    global _RUN_CONTAINER
    if not _CONTAINER_CREATED or not _RUN_CONTAINER:
        return
    shutil.rmtree(_RUN_CONTAINER, ignore_errors=True)
    _RUN_CONTAINER = None

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

PASS = 0
FAIL = 0
FAILED_NAMES = []

def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok]   %s" % name)
    else:
        FAIL += 1
        FAILED_NAMES.append(name)
        print("  [FAIL] %s  %s" % (name, detail))

def find_chrome():
    for p in CHROME_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return None

PROBE_HTML = r"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><title>t</title>
<!-- 有了 base，页面即使放在 tests/_tmp_toolcard/... 下，也能加载到项目根的真实 static/* -->
<base href="__ROOT_URL__">
<link rel="stylesheet" href="static/css/app.css">
</head><body style="margin:0;padding:10px">
<div id="host" style="width:1100px"></div>
<pre id="out"></pre>
<script src="static/js/app.core.js"></script>
<script src="static/js/app.usage.js"></script>
<script src="static/js/app.editor.js"></script>
<script src="static/js/app.diff.js"></script>
<script src="static/js/app.filetree.js"></script>
<script src="static/js/app.render.js"></script>
<script src="static/js/app.events.js"></script>
<script src="static/js/app.plan.js"></script>
<script src="static/js/app.conv.js"></script>
<script src="static/js/app.ui.js"></script>
<script src="static/js/app.bootstrap.js"></script>
<script>
function mkBubble(inner) {
  // 必须是真实的 .msg-bubble 上下文，pre-wrap 继承链才成立
  var b = document.createElement('div');
  b.className = 'msg-bubble';
  var c = document.createElement('div');
  c.className = 'bubble-content';
  c.innerHTML = inner;
  b.appendChild(c);
  document.getElementById('host').appendChild(b);
  return b;
}
function h(el) { return el ? el.getBoundingClientRect().height : -1; }

window.addEventListener('load', function () {
  var R = {};
  var tool = { name: 'Memory', tool_id: 'tc1', status: 'done',
    input: { action: 'save', category: 'project_facts',
             text: 'x' },                                  // 多行 JSON（prettify 后带缩进）
    output: '[Memory] 已保存到 [project_facts]: hello' };
  var msg = { role: 'assistant', content: '', tools: [tool], _ts: 1, _toolsExpanded: {} };

  // 1) 折叠态工具卡（真实 renderTool 输出，含模板缩进）
  var b1 = mkBubble(renderTool(tool, msg));
  var blk1 = b1.querySelector('.tool-block');
  R.toolCollapsed = h(blk1);
  R.toolCollapsedWS = getComputedStyle(blk1).whiteSpace;
  R.toolCollapsedCls = blk1.className;
  R.toolBodyCollapsed = h(blk1.querySelector('.tool-body'));

  // 2) 对照组：把 white-space 强行还原成 pre-wrap（模拟修复前的行为）
  var b1b = mkBubble(renderTool(tool, msg));
  var blk1b = b1b.querySelector('.tool-block');
  blk1b.style.whiteSpace = 'pre-wrap';
  R.toolCollapsedLegacy = h(blk1b);

  // 3) 展开态
  var b2 = mkBubble(renderTool(tool, Object.assign({}, msg, { tools: [tool], _toolsExpanded: { tc1: true } })));
  var blk2 = b2.querySelector('.tool-block');
  R.toolExpanded = h(blk2);
  var outs = blk2.querySelectorAll('.tool-out');
  R.toolOutCount = outs.length;
  R.toolOutWS = outs.length ? getComputedStyle(outs[0]).whiteSpace : '';
  R.toolOutH = outs.length ? h(outs[0]) : -1;

  // 4) 思考块（极简折叠态 / 展开态），.think-body 必须保留 pre-wrap
  var tb = mkBubble(renderThinkingBlock('line1\nline2\nline3', 'done', { _ts: 1 }));
  R.thinkMin = h(tb.querySelector('.think-block'));
  var tb2 = mkBubble(renderThinkingBlock('line1\nline2\nline3', 'done', { _ts: 1, _thinkExpanded: true }));
  R.thinkExpanded = h(tb2.querySelector('.think-block'));
  R.thinkBodyWS = getComputedStyle(tb2.querySelector('.think-body')).whiteSpace;

  // 5) 气泡状态栏
  var sb = mkBubble(renderBubbleStatusBar({ role: 'assistant', content: 'x', _phase: 'writing', _ts: 1 }));
  R.statusBar = h(sb.querySelector('.bubble-status-bar'));

  document.getElementById('out').textContent = 'RESULT_JSON:' + JSON.stringify(R);
});
</script></body></html>
"""

def main():
    chrome = find_chrome()
    if not chrome:
        print("  未找到 Chrome/Edge，跳过布局测试")
        print("0 通过 / 0 失败 (skipped)")
        return 0

    # 写进"运行容器"，不碰项目根目录。用 <base> 指向根目录，static/* 照常解析。
    root_url = "file:///" + ROOT.replace("\\", "/").rstrip("/") + "/"
    tmp_path = os.path.join(_container(), "harness.html")
    with io.open(tmp_path, "w", encoding="utf-8") as f:
        f.write(PROBE_HTML.replace("__ROOT_URL__", root_url))

    url = "file:///" + tmp_path.replace("\\", "/")
    # ★ 2026-09-29 修：本机 chrome --dump-dom 恒返回 0 字节（新旧 headless 都试过），
    #   这条测试因此长期恒红 —— 工具卡片高度的退化**完全测不出来**。
    #   改走 _dom_probe：Playwright 主通道 + chrome dump-dom 备用。
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _dom_probe import get_dom
    dom, _how = get_dom(url, report=True)
    if not dom:
        print("  没拿到渲染结果（Playwright 与 chrome --dump-dom 都取不到 DOM）")
        print("0 通过 / 1 失败")
        return 1

    m = re.search(r"RESULT_JSON:(\{.*?\})</pre>", dom, re.S)
    if not m:
        print("  没拿到测量结果，Chrome 输出片段：")
        print("  " + (dom[:400] or "(空)").replace("\n", " "))
        print("0 通过 / 1 失败")
        return 1

    R = json.loads(m.group(1))
    print("  实测：toolCollapsed=%.1f (legacy=%.1f) expanded=%.1f thinkMin=%.1f statusBar=%.1f"
          % (R["toolCollapsed"], R["toolCollapsedLegacy"], R["toolExpanded"],
             R["thinkMin"], R["statusBar"]))

    # 1) 折叠态必须是"一行"的高度（修复前 ~139px）
    check("折叠态工具卡是一行高度（<=45px）", R["toolCollapsed"] <= 45,
          "实测 %.1fpx（>45 说明 pre-wrap 空白又回来了）" % R["toolCollapsed"])
    check("折叠态工具卡确实带 tool-collapsed", "tool-collapsed" in R["toolCollapsedCls"],
          R["toolCollapsedCls"])
    check("折叠态 tool-body 收起到 <=2px", R["toolBodyCollapsed"] <= 2,
          "实测 %.1fpx" % R["toolBodyCollapsed"])

    # 2) 敏感性：人为还原 pre-wrap 必须撑高，否则这个测试抓不到退化
    check("对照组（强改回 pre-wrap）会被撑高（测试有效）",
          R["toolCollapsedLegacy"] >= R["toolCollapsed"] + 50,
          "legacy=%.1f fixed=%.1f" % (R["toolCollapsedLegacy"], R["toolCollapsed"]))

    # 3) 展开态仍然能装下内容
    check("展开态明显高于折叠态（折叠真的收起了内容）",
          R["toolExpanded"] >= R["toolCollapsed"] + 100,
          "expanded=%.1f collapsed=%.1f" % (R["toolExpanded"], R["toolCollapsed"]))

    # 4) JSON 缩进不能被吃（.tool-out 必须保留 pre-wrap）
    check("工具卡 white-space 已重置为 normal", R["toolCollapsedWS"] == "normal",
          R["toolCollapsedWS"])
    check(".tool-out 仍保留 pre-wrap", R["toolOutWS"] == "pre-wrap", R["toolOutWS"])
    check(".tool-out 渲染出了多行内容（高度 >30px）", R["toolOutH"] > 30,
          "实测 %.1fpx / %d 个 tool-out" % (R["toolOutH"], R["toolOutCount"]))

    # 5) 同类组件
    check("极简思考块是一行高度（<=40px）", R["thinkMin"] <= 40, "实测 %.1fpx" % R["thinkMin"])
    check("展开思考块高于极简态", R["thinkExpanded"] > R["thinkMin"] + 40,
          "expanded=%.1f min=%.1f" % (R["thinkExpanded"], R["thinkMin"]))
    check(".think-body 仍保留 pre-wrap", R["thinkBodyWS"] == "pre-wrap", R["thinkBodyWS"])
    check("气泡状态栏是一行高度（<=45px）", R["statusBar"] <= 45, "实测 %.1fpx" % R["statusBar"])

    print()
    if FAIL:
        print("失败用例：%s" % ", ".join(FAILED_NAMES))
    print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())

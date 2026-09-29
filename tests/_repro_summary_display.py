"""复现：任务完成后最终总结不显示（只看到工具卡片清单）。

现象（2026-09-30 主人截图）：会话 16153accb8ec 跑完后，气泡里从上到下全是
工具卡片，**看不到 2616 字的最终交付说明**。落盘数据里该总结明明在
（messages[-1].content 长度 2616）。

本脚本用**真实落盘数据** + **真实前端渲染代码**在浏览器里量：
最终正文是否真的出现在 DOM 里、是否可见、被多少工具卡片挤到了哪里。

运行： python tests/_repro_summary_display.py
"""
import io
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CONV = os.path.join(ROOT, "data", "conversations", "16153accb8ec.json")

# 按 index.html 的真实顺序加载渲染链路（escapeHtml 在 app.usage.js，漏了就崩）
JS_FILES = ["app.core.js", "app.plain.js", "app.usage.js", "app.editor.js",
            "app.diff.js", "app.filetree.js", "app.render.js", "app.events.js",
            "app.plan.js", "app.conv.js", "app.ui.js", "app.compact.js",
            "app.bootstrap.js"]

PROBE = r"""
  const R = {};
  try {
    const msgs = DATA.turn;
    if (typeof rehydrateToolCards === 'function') rehydrateToolCards(msgs);

    const host = document.getElementById('messages');
    host.innerHTML = '';
    msgs.forEach((m) => {
      if (m.role === 'assistant' || m.role === 'user') {
        host.appendChild(buildRow(m));
      }
    });

    const allText = host.textContent || '';
    R.headlineFound = allText.indexOf('优化完成') >= 0;

    const mdBlocks = Array.from(host.querySelectorAll('.msg-content'));
    R.mdBlockCount = mdBlocks.length;
    R.mdBlocks = mdBlocks.map((e) => {
      const t = (e.textContent || '');
      const rect = e.getBoundingClientRect();
      return { len: t.length, head: t.slice(0, 26), h: Math.round(rect.height),
               top: Math.round(rect.top), visible: rect.height > 0 };
    }).slice(-8);

    R.toolBlocks = host.querySelectorAll('.tool-block').length;
    R.rowCount = host.querySelectorAll('.msg-row').length;
    R.bodyH = Math.round(host.getBoundingClientRect().height);

    // 每条 assistant 行各自渲染出一个 .msg-bubble；实时渲染里"一轮只有一个气泡"，
    // 若这里数量远大于 1，就是"一轮被拆成 N 个气泡"（截图里正是这个观感）
    R.bubbles = host.querySelectorAll('.msg-bubble').length;

    // 每个正文块的父行是不是同一个气泡
    const rowsWrapped = new Set();
    mdBlocks.forEach((e) => {
      const b = e.closest('.msg-row');
      if (b) rowsWrapped.add(b);
    });
    R.rowsWithMd = rowsWrapped.size;

    // 正文块里"其实是工具卡片"的数量（含 tool-block 的正文块）
    R.mdBlocksHoldingTools =
      Array.from(mdBlocks).filter((e) => e.querySelector('.tool-block')).length;

    // 最终总结块的位置：是不是排在一大堆工具卡片之后、甚至被裁掉
    const lastMd = mdBlocks[mdBlocks.length - 1];
    R.lastMdBottom = lastMd ? Math.round(lastMd.getBoundingClientRect().bottom) : -1;
    R.lastMdLen = lastMd ? (lastMd.textContent || '').length : 0;
  } catch (e) {
    R.error = String((e && e.stack) || e).slice(0, 800);
  }
  document.getElementById('out').textContent = 'RESULT_JSON:' + JSON.stringify(R);
"""


def build_harness():
    conv = json.load(io.open(CONV, encoding="utf-8"))
    msgs = conv["messages"]
    last_user = 0
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("role") == "user":
            last_user = i
            break
    turn = msgs[last_user + 1:]

    # ★ 数据不能内联进 <script>：工具输出里有 "</script>" 和裸换行，
    #   会把内联脚本直接打断（实测 "Invalid or unexpected token"）。
    #   改为独立 .js 文件赋给全局变量。
    data_js = "window.__TURN_DATA = " + json.dumps({"turn": turn}, ensure_ascii=False) + ";"

    scripts = "\n".join('<script src="__ROOT__static/js/%s"></script>' % f
                        for f in JS_FILES)
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">\n'
        '<link rel="stylesheet" href="__ROOT__static/css/app.css">\n'
        '</head><body>\n'
        '<div id="app"><div id="main"><div id="messages"></div></div></div>\n'
        '<pre id="out"></pre>\n'
        '<script>window.__BOOT_QUIET = true;</script>\n'
        '<script src="__ROOT__static/js/_repro_turn_data.js"></script>\n'
        + scripts + '\n'
        '<script>\n'
        'const DATA = window.__TURN_DATA || {turn: []};\n'
        'setTimeout(() => {\n'
        + PROBE +
        '}, 1200);\n'
        '</script>\n</body></html>\n'
    )
    return html, data_js


def main():
    from _dom_probe import get_dom

    html, data_js = build_harness()
    root_url = "file:///" + ROOT.replace("\\", "/").rstrip("/") + "/"
    html = html.replace("__ROOT__", root_url)

    # 数据 .js 写进 static/js 下（与 harness 同源，file:// 下才可加载）
    data_path = os.path.join(ROOT, "static", "js", "_repro_turn_data.js")
    html_path = os.path.join(tempfile.gettempdir(), "_repro_summary_display.html")
    io.open(data_path, "w", encoding="utf-8").write(data_js)
    io.open(html_path, "w", encoding="utf-8").write(html)

    try:
        url = "file:///" + html_path.replace("\\", "/")
        dom = get_dom(url)
    finally:
        try:
            os.remove(data_path)
        except OSError:
            pass

    if not dom:
        print("未能取得渲染结果")
        return 1
    m = re.search(r"RESULT_JSON:(\{.*?\})</pre>", dom, re.S)
    if not m:
        print("探针没有产出结果")
        i = dom.find('id="out"')
        print(dom[max(0, i - 200):i + 400])
        return 1

    R = json.loads(m.group(1))
    if R.get("error"):
        print("渲染出错：")
        print(R["error"])
        return 1

    print("复现：任务完成后最终总结的渲染情况")
    print("=" * 62)
    print("  「优化完成」出现在 DOM 里 :", R["headlineFound"])
    print("  正文块 .msg-content 数量    :", R["mdBlockCount"])
    print("  工具块 .tool-block 数量     :", R["toolBlocks"])
    print("  气泡 .msg-bubble 数量       :", R["bubbles"], " ← 实时渲染里一轮应只有 1 个")
    print("  承载正文的消息行数          :", R["rowsWithMd"])
    print("  含工具块的正文块            :", R["mdBlocksHoldingTools"])
    print("  消息行数                    :", R["rowCount"])
    print("  内容总高                    :", R["bodyH"], "px")
    print("  末个正文块长度 / 底边       :", R["lastMdLen"], "/", R["lastMdBottom"])
    print()
    print("  末尾 8 个正文块：")
    for b in R["mdBlocks"]:
        print("    len=%-6d h=%-5d top=%-6d visible=%-5s %s"
              % (b["len"], b["h"], b["top"], b["visible"], b["head"]))
    print()
    print("结论：最终总结 %s" % ("已渲染到 DOM" if R["headlineFound"] else "★ 没有渲染到 DOM（复现成功）"))
    return 0 if R["headlineFound"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

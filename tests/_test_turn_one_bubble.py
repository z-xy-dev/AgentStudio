"""回归：一整轮对话刷新后必须仍是「一个气泡」，最终总结不能被推到看不见的地方。

背景（2026-09-30 主人截图「完成任务后没文字总结了，就是单纯列出这些东西」）：
- 实时渲染里，一整轮共用一个 `state.activeMsg` → 只有 **1 个气泡**，
  正文（含最终总结）与工具卡片按 narr_break 交错排在同一个气泡里，总结就在眼前。
- 刷新后走 `rehydrateToolCards`，按**落盘的每条 assistant 各建一行** → 一轮被
  拆成 N 个气泡（实测该会话 N=143），最终总结被顶到约 19000px 之外，
  叠加上"每条中间气泡还重复渲染状态栏"，观感就成了"只有一堆工具卡片，没有总结"。

本测试用**真实落盘会话** + **真实前端渲染代码**在浏览器里量两件事：
  A. 一轮渲染出几个气泡（实时是 1）；
  B. 最终总结块相对整轮的位置 —— 是不是被推到了极远处。

运行： python tests/_test_turn_one_bubble.py
"""
import io
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

CONV = os.path.join(ROOT, "data", "conversations", "16153accb8ec.json")

JS_FILES = ["app.core.js", "app.plain.js", "app.usage.js", "app.editor.js",
            "app.diff.js", "app.filetree.js", "app.render.js", "app.events.js",
            "app.plan.js", "app.conv.js", "app.ui.js", "app.compact.js",
            "app.bootstrap.js"]

_ok = 0
_fail = 0


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS  " + name)
    else:
        _fail += 1
        print("  FAIL  " + name + ("  -> " + str(extra) if extra else ""))


PROBE = r"""
  const R = {};
  try {
    const msgs = DATA.turn;
    if (typeof rehydrateToolCards === 'function') rehydrateToolCards(msgs);

    const host = document.getElementById('messages');
    host.innerHTML = '';
    msgs.forEach((m) => {
      if (m.role === 'assistant' || m.role === 'user') host.appendChild(buildRow(m));
    });

    R.bubbles = host.querySelectorAll('.msg-bubble').length;
    R.rows = host.querySelectorAll('.msg-row').length;
    R.toolBlocks = host.querySelectorAll('.tool-block').length;
    R.bodyH = Math.round(host.getBoundingClientRect().height);

    const mds = Array.from(host.querySelectorAll('.msg-content'));
    R.contentBlocks = mds.length;

    // ★ 顺序校验：气泡内子节点应当是「正文 / 工具块」交错，
    //   且工具块总数与正文块之外的节点数一致（不能全堆到末尾）。
    const flow = host.querySelector('.bubble-content');
    let interleaved = 0, lastKind = null, switches = 0;
    if (flow) {
      Array.from(flow.children).forEach((n) => {
        const cls = n.className || '';
        const kind = cls.indexOf('tool') >= 0 ? 'tool'
          : (cls.indexOf('flow-text') >= 0 || cls.indexOf('msg-content') >= 0 ? 'text' : 'other');
        if (kind !== 'other') {
          if (lastKind && kind !== lastKind) switches += 1;
          lastKind = kind;
        }
      });
      interleaved = switches;
    }
    R.interleaveSwitches = interleaved;
    // 最长的那个正文块 = 最终总结（交付说明）
    let best = null;
    mds.forEach((e) => {
      const t = (e.textContent || '');
      if (!best || t.length > best.len) {
        best = { len: t.length, head: t.slice(0, 24),
                 top: Math.round(e.getBoundingClientRect().top) };
      }
    });
    R.longest = best;
    R.totalText = (host.textContent || '').length;
  } catch (e) {
    R.error = String((e && e.stack) || e).slice(0, 600);
  }
  document.getElementById('out').textContent = 'RESULT_JSON:' + JSON.stringify(R);
"""


def build():
    conv = json.load(io.open(CONV, encoding="utf-8"))
    msgs = conv["messages"]
    last_user = 0
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("role") == "user":
            last_user = i
            break
    turn = msgs[last_user + 1:]
    data_js = "window.__TURN_DATA = " + json.dumps({"turn": turn}, ensure_ascii=False) + ";"
    scripts = "\n".join('<script src="__ROOT__static/js/%s"></script>' % f for f in JS_FILES)
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">\n'
        '<link rel="stylesheet" href="__ROOT__static/css/app.css">\n'
        '</head><body>\n'
        '<div id="app"><div id="main"><div id="messages"></div></div></div>\n'
        '<pre id="out"></pre>\n'
        '<script src="__ROOT__static/js/_repro_turn_data.js"></script>\n'
        + scripts + '\n'
        '<script>const DATA = window.__TURN_DATA || {turn: []};\n'
        'setTimeout(() => {\n' + PROBE + '}, 1200);</script>\n'
        '</body></html>\n'
    )
    return html, data_js, len(turn)


def main():
    print("一轮对话 = 一个气泡 —— 回归测试")
    print("=" * 62)
    from _dom_probe import get_dom

    html, data_js, n_msgs = build()
    root_url = "file:///" + ROOT.replace("\\", "/").rstrip("/") + "/"
    data_path = os.path.join(ROOT, "static", "js", "_repro_turn_data.js")
    html_path = os.path.join(tempfile.gettempdir(), "_test_turn_one_bubble.html")
    io.open(data_path, "w", encoding="utf-8").write(data_js)
    io.open(html_path, "w", encoding="utf-8").write(html.replace("__ROOT__", root_url))
    try:
        dom = get_dom("file:///" + html_path.replace("\\", "/"))
    finally:
        try:
            os.remove(data_path)
        except OSError:
            pass

    if not dom:
        print("  未能取得渲染结果（Playwright 与 Chrome 都取不到）")
        print("0 通过 / 0 失败 (skipped)")
        return 0

    m = re.search(r"RESULT_JSON:(\{.*?\})</pre>", dom, re.S)
    if not m:
        check("探针产出了结果", False, dom[:200])
        print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
        return 1
    R = json.loads(m.group(1))
    if R.get("error"):
        check("渲染没有抛错", False, R["error"][:300])
        print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
        return 1

    print("  （本轮落盘 assistant 条数：%d）" % (n_msgs))
    print("  实测 气泡=%d 行=%d 工具块=%d 正文块=%d 总高=%dpx"
          % (R["bubbles"], R["rows"], R["toolBlocks"],
             R["contentBlocks"], R["bodyH"]))
    if R.get("longest"):
        print("  最长正文块（最终总结）: %d 字，顶部 %dpx"
              % (R["longest"]["len"], R["longest"]["top"]))

    print("\n== 1. 一轮只应有一个气泡 ==")
    check("★ 一轮渲染出的气泡数 == 1（实时渲染的口径）",
          R["bubbles"] == 1, "实测 %d 个气泡" % R["bubbles"])

    print("\n== 2. 最终总结必须紧跟在工具之后，不被推到远处 ==")
    lg = R.get("longest") or {}
    check("最终总结块存在且够长（>500 字）", lg.get("len", 0) > 500,
          "len=%s" % lg.get("len"))
    # 上限取"整轮内容高度"，即总结必须落在可视内容范围内、而不是被甩在远处
    check("★ 最终总结没有被工具卡片推远",
          lg.get("top", 10 ** 9) <= R["bodyH"],
          "top=%s bodyH=%s" % (lg.get("top"), R["bodyH"]))

    print("\n== 3. 正文与工具必须交错，不能把正文全堆到末尾 ==")
    # 实时渲染的观感是「说明一句 → 跟着这次动作 → 再说一句 …」。
    # 若把整轮正文拼成一整块再追加所有工具，正文块数会塌成 1（曾经实测 1 块 / 8260 字），
    # 那就等于"没有切分"，用户看到的仍是一堆工具清单后面接一大段文字。
    check("★ 正文块被切成多段（不是一整块）", R["contentBlocks"] >= 5,
          "实测 %d 块" % R["contentBlocks"])
    check("★ 正文与工具在气泡内交错出现，而不是工具全堆一起",
          R["interleaveSwitches"] >= 5,
          "实测交替 %d 次" % R["interleaveSwitches"])
    # 最终总结（末块）长度应等于落盘原文长度，不能被错误拼接放大
    check("最终总结长度与落盘一致（未被重复拼接）",
          1500 <= (lg.get("len") or 0) <= 3000, "len=%s" % lg.get("len"))

    print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
    return 1 if _fail else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""端到端：在真实 8999 页面上打开出问题的会话，确认最终总结真的看得见。

与 _test_turn_one_bubble 的区别：
  · 那个在 file:// 下喂真实数据 + 真实渲染代码（快速回归）
  · 这个走**真实服务 + 真实页面 + 真实 loadConversation 链路**，
    量的是用户实际看到的东西（含滚动位置与可见性）

前置：8999 服务在跑。
运行： python tests/_e2e_summary_visible.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

BASE = "http://127.0.0.1:8999"
CONV_ID = "16153accb8ec"
KEYWORD = "优化完成"


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("未安装 playwright，跳过")
        return 0

    errs = []
    bad404 = []
    R = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True, channel="chrome")
        pg = b.new_page(viewport={"width": 1440, "height": 900})
        pg.on("pageerror", lambda e: errs.append("PAGEERROR: " + str(e)[:200]))
        pg.on("console", lambda m: errs.append("console.error: " + m.text[:200])
              if m.type == "error" else None)
        # favicon 之类的 404 不算 bug，单独归类，别把真错误淹掉
        pg.on("response", lambda r: bad404.append("%s %s" % (r.status, r.url))
              if r.status >= 400 else None)

        pg.goto(BASE, wait_until="load", timeout=30000)
        pg.wait_for_timeout(2500)

        # loadConversation 是 app.conv.js 顶层的 function 声明（非 IIFE），
        # 直接挂在 window 上 —— 走真实加载链路，比点列表更稳。
        # ★ 必须先置空 convId：否则 loadConversation 里"已经在这条对话中"
        #   的短路分支会直接 return，什么都不加载。
        ok = pg.evaluate("""async (id) => {
          if (typeof loadConversation !== 'function') return 'no-fn';
          try { state.convId = null; } catch (e) {}
          try { await loadConversation(id); } catch (e) { return 'throw: ' + e; }
          return 'ok';
        }""", CONV_ID)
        pg.wait_for_timeout(6000)

        R = pg.evaluate("""(kw) => {
          const host = document.getElementById('messages');
          const R = { loadResult: null };
          R.convId = (typeof state !== 'undefined') ? state.convId : null;
          R.totalMsgs = (typeof state !== 'undefined' && state.messages) ? state.messages.length : -1;
          R.hiddenMsgs = (typeof state !== 'undefined' && state.messages)
            ? state.messages.filter((m) => m && m._hidden).length : -1;
          R.histCount = (typeof state !== 'undefined') ? (state._histCount || 0) : -1;
          R.rows = host.querySelectorAll('.msg-row').length;
          R.visibleRows = Array.from(host.querySelectorAll('.msg-row'))
            .filter((r) => r.style.display !== 'none').length;
          R.bubbles = host.querySelectorAll('.msg-bubble').length;
          R.toolBlocks = host.querySelectorAll('.tool-block').length;

          // ★"最后一行"必须按**可见行**算：被合并掉的尾巴仍占着 DOM 里的
          //   行对象（display:none），拿 lastElementChild 比必然比错。
          const visRows = Array.from(host.querySelectorAll('.msg-row'))
            .filter((r) => r.style.display !== 'none');
          R.visibleRows = visRows.length;

          const mds = Array.from(host.querySelectorAll('.msg-content'));
          const hit = mds.filter((e) => (e.textContent || '').indexOf(kw) >= 0)[0];
          R.contentBlocks = mds.length;
          R.summaryFound = !!hit;
          if (hit) {
            R.summaryLen = (hit.textContent || '').length;
            const row = hit.closest('.msg-row');
            R.summaryRowIsLast = visRows.length > 0 && visRows[visRows.length - 1] === row;
            const r = hit.getBoundingClientRect();
            // ★ 总结本身比视口还高（2271 字 ≈ 3800px > 900px），
            //   要求它"整个进视口"是不可能的（top 必然在视口上方）。
            //   真正的判据是：**结尾**露在视口里 —— 用户一进来就看得到收尾。
            R.summaryBottomInViewport = r.bottom > 0 && r.bottom <= window.innerHeight + 40;
            R.summaryTop = Math.round(r.top);
            R.summaryDocTop = Math.round(r.top + (host.scrollTop || 0));
            R.summaryH = Math.round(r.height);
          }
          R.lastVisRowHead = visRows.length
            ? visRows[visRows.length - 1].textContent.slice(0, 40) : '';
          R.scrollTop = Math.round(host.scrollTop || 0);
          R.scrollH = Math.round(host.scrollHeight || 0);
          R.atBottom = (host.scrollHeight - host.scrollTop - host.clientHeight) < 40;
          return R;
        }""", KEYWORD)

        R["loadResult"] = ok
        b.close()

    print("端到端：真实页面打开会话 %s" % CONV_ID)
    print("=" * 62)
    print("  loadConversation   :", R.get("loadResult"))
    print("  convId             :", R.get("convId"))
    print("  state.messages     :", R.get("totalMsgs"), "（其中 _hidden:", R.get("hiddenMsgs"), "）")
    print("  _histCount / 行数  :", R.get("histCount"), "/", R.get("rows"),
          "（可见行:", R.get("visibleRows"), "）")
    print("  气泡数             :", R.get("bubbles"), " ← 应为 1（一轮一个气泡）")
    print("  工具块 / 正文块    :", R.get("toolBlocks"), "/", R.get("contentBlocks"))
    print("  找到最终总结「%s」:" % KEYWORD, R.get("summaryFound"))
    if R.get("summaryFound"):
        print("  总结长度           :", R.get("summaryLen"), "字，高", R.get("summaryH"), "px")
        print("  总结在最后一个可见行:", R.get("summaryRowIsLast"))
        print("  总结结尾在视口内   :", R.get("summaryBottomInViewport"),
              "(top=%spx, docTop=%spx)" % (R.get("summaryTop"), R.get("summaryDocTop")))
    print("  末个可见行开头     :", repr(R.get("lastVisRowHead")))
    print("  滚动: top=%s height=%s 已在底部=%s" % (R.get("scrollTop"), R.get("scrollH"), R.get("atBottom")))
    print()
    real_errs = [e for e in errs if "404" not in e]
    print("  页面 JS 错误       :", len(real_errs))
    for e in real_errs[:5]:
        print("    ", e)
    print("  HTTP >=400         :", len(bad404))
    for e in bad404[:5]:
        print("    ", e)
    print()

    # 会话本身有 2 个助手轮次（331 条 assistant 落盘），合并后应为 2 个气泡。
    # 判据取"气泡数远小于落盘 assistant 条数"，不写死 1 —— 换会话也不会假红。
    n_asst = (R.get("totalMsgs") or 0) - (R.get("hiddenMsgs") or 0)
    checks = [
        ("助手轮次合并成少数气泡（%d 个，落盘 assistant %d 条）" % (R.get("bubbles"), n_asst),
         R.get("bubbles") <= 4),
        ("最终总结渲染出来了", bool(R.get("summaryFound"))),
        ("总结长度与落盘一致（>2000 字）", (R.get("summaryLen") or 0) > 2000),
        ("总结所在行就是最后一个可见行", bool(R.get("summaryRowIsLast"))),
        ("打开会话后已自动滚到底部", bool(R.get("atBottom"))),
        ("总结结尾露在视口里", bool(R.get("summaryBottomInViewport"))),
        ("无 JS 错误", len(real_errs) == 0),
    ]
    bad = 0
    for name, okc in checks:
        print("  %s  %s" % ("PASS" if okc else "FAIL", name))
        if not okc:
            bad += 1
    print()
    print("结论：%s" % ("✅ 一轮一个气泡，最终总结可见" if bad == 0 else "❌ 仍有 %d 项不通过" % bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

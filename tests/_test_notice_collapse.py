"""过程提示折叠 —— 守卫测试。

背景（2026-09-30 修）：一条长任务一轮能攒出几十条 notice，绝大多数是
"自动检索到 N 段代码"这类过程流水。全部平铺要占一千多 px，把本轮最后的
文字总结顶出屏幕 —— 用户打开会话只看到一屏提示，就会以为"AI 没给总结"。

修法：告警类（限流/失败，需要你动手）永远展开；普通过程提示超过 2 条就
整组折进原生 <details>。

★ 用真实页面里的 `buildInner()` 跑，而不是在源码里 grep 字符串：
  grep 形状断言在改名/加注释时会假红（历史教训：把 _warn 抽成 _isWarn
  函数就把一条绑死 `const _warn = /.../.test` 的断言搞红了）。

前置：8999 服务在跑（只为拿到加载好的前端环境，不依赖会话数据）。
运行： python tests/_test_notice_collapse.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

BASE = "http://127.0.0.1:8999"
CSS = os.path.join(ROOT, "static", "css", "app.css")

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s%s" % (name, ("  → " + str(extra)[:300]) if extra else ""))


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("未安装 playwright，跳过")
        return 0

    PLAIN = ["🔍 自动检索到 3 段相关代码，已注入上文"] * 1
    MANY = ["🔍 自动检索到 %d 段相关代码，已注入上文" % (i + 1) for i in range(6)]
    WARN = "⏳ 被服务商限流（第 1/3 次重试）：约等 6 秒后自动继续"

    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True, channel="chrome")
        pg = b.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(BASE, wait_until="load", timeout=30000)
        pg.wait_for_timeout(2000)

        def render(notices):
            return pg.evaluate("""(notices) => {
              const msg = { role: 'assistant', content: '最终总结正文', _notices: notices };
              const html = buildInner(msg);
              // 用真实 DOM 解析，别用正则数标签
              const d = document.createElement('div');
              d.innerHTML = html;
              const list = d.querySelector('.notice-list');
              if (!list) return { hasList: false };
              const det = list.querySelector('details.notice-more');
              const outside = Array.from(list.children)
                .filter((c) => c.tagName !== 'DETAILS')
                .filter((c) => c.classList.contains('notice-item'));
              const inside = det ? Array.from(det.querySelectorAll('.notice-item')) : [];
              return {
                hasList: true,
                hasDetails: !!det,
                summaryText: det ? (det.querySelector('summary') || {}).textContent || '' : '',
                outsideCount: outside.length,
                outsideWarn: outside.filter((c) => c.classList.contains('notice-warn')).length,
                insideCount: inside.length,
                total: outside.length + inside.length,
              };
            }""", notices)

        r_few = render(PLAIN * 2)
        r_many = render(MANY)
        r_mix = render([MANY[0], WARN, MANY[1], MANY[2], MANY[3], MANY[4], MANY[5]])
        b.close()

    css = ""
    try:
        with open(CSS, encoding="utf-8") as f:
            css = f.read()
    except Exception as e:
        print("读 CSS 失败:", e)

    print("过程提示折叠 —— 守卫测试")
    print("=" * 62)

    print("\n== 1. 只有 1~2 条时没必要折，直接看 ==")
    check("1~2 条提示时不折叠（没有 details）", r_few.get("hasList") and not r_few.get("hasDetails"), r_few)
    check("1~2 条提示全部可见（outside == 2）", r_few.get("outsideCount") == 2, r_few)

    print("\n== 2. 过程提示多了必须折叠 ==")
    check("6 条过程提示 → 出现折叠块 details.notice-more", bool(r_many.get("hasDetails")), r_many)
    check("折叠后正文区不再平铺提示（outside == 0）", r_many.get("outsideCount") == 0, r_many)
    check("折叠后一条都不丢（details 内 6 条）", r_many.get("insideCount") == 6, r_many)
    check("折叠标题写明条数", ("6" in (r_many.get("summaryText") or "")), r_many.get("summaryText"))

    print("\n== 3. 告警类永远展开，不能折起来 ==")
    check("限流提示留在折叠块外面（用户必须看到）", r_mix.get("outsideCount") == 1, r_mix)
    check("限流提示带 notice-warn 暖色样式", r_mix.get("outsideWarn") == 1, r_mix)
    check("普通提示照旧折叠（details 内 6 条）", r_mix.get("insideCount") == 6, r_mix)
    check("提示总数没变（1 + 6 = 7）", r_mix.get("total") == 7, r_mix)

    print("\n== 4. 前端加了 class 必须同步确认 CSS 里有定义 ==")
    check("app.css 里有 .notice-more 定义", ".notice-more" in css)
    check("app.css 里有 .notice-more > summary 定义", ".notice-more > summary" in css)

    print("\n结果: %d 通过 / %d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""为项目说明书截取界面截图。
用本机已装的 Chrome + playwright 打开 127.0.0.1:8999，
逐个打开功能面板并截图到 docs/images/（覆盖式）。
策略：直接用 page.evaluate 调 JS（openModal / rp-tab.click），避开遮挡点击超时。

依赖：pip install playwright（并用本机 Chrome，无需 playwright install）
前置：AgentStudio 服务已启动在 8999
用法：python scripts/_shot_manual.py
"""
import os
import time

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根
OUT = os.path.join(ROOT, "docs", "images")
os.makedirs(OUT, exist_ok=True)
URL = "http://127.0.0.1:8999/"

# ---------- 1) 模态面板（20 个）----------
MODALS = [
    ("10_settings", "settingsModal", "设置面板"),
    ("11_model_dash", "modelDashModal", "模型总台"),
    ("12_conv_manage", "convManageModal", "会话管理"),
    ("13_idx", "idxModal", "代码索引管理"),
    ("14_mcp", "mcpModal", "MCP 工具接入"),
    ("15_memory", "memoryAddModal", "记忆（项目记忆）"),
    ("16_perm", "permModal", "权限申请"),
    ("17_plan", "planModal", "计划审批"),
    ("18_rule", "ruleModal", "规则"),
    ("19_sched", "schedModal", "定时任务"),
    ("20_skill", "skillModal", "技能"),
    ("21_slash", "slashModal", "斜杠命令"),
    ("22_trace", "traceModal", "运行轨迹"),
    ("23_usage", "usageModal", "用量统计"),
    ("24_wf", "wfModal", "工作流"),
    ("25_whitelist", "whitelistModal", "白名单"),
    ("26_compact", "compactModal", "上下文压缩"),
    ("27_dir", "dirModal", "选择目录"),
    ("28_gitdiff", "gitDiffModal", "Git 差异查看"),
    ("29_wfrun", "wfRunModal", "工作流运行"),
]

# ---------- 2) 侧栏 tab（8 个）----------
TABS = [
    ("30_tab_terminal", "terminal", "终端"),
    ("31_tab_files", "files", "文件树/编辑器"),
    ("32_tab_git", "git", "Git 工作台"),
    ("33_tab_preview", "preview", "网页预览"),
    ("34_tab_tasks", "tasks", "后台任务"),
    ("35_tab_timeline", "timeline", "时间线"),
    ("36_tab_tools", "tools", "工具面板"),
    ("37_tab_ports", "ports", "端口占用"),
]


def shot(page, name, desc):
    p = os.path.join(OUT, name + ".png")
    page.screenshot(path=p, full_page=False)
    sz = os.path.getsize(p)
    print("  OK %-20s %8d bytes  %s" % (name, sz, desc))
    return p


def wait_data(page, sec=3.5):
    """等异步数据回填（状态栏/网格是 fetch 后渲染的）。"""
    try:
        page.wait_for_load_state("networkidle", timeout=int(sec * 1000))
    except Exception:
        pass
    time.sleep(sec)


def call(page, expr):
    """在页面里执行一段表达式（如 loadIdxRepos()），失败不中断。"""
    try:
        return page.evaluate("(src)=>{try{return eval(src);}catch(e){return 'ERR:'+e.message}}", expr)
    except Exception as e:
        return "ERR:" + str(e)[:60]


def main():
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            print("用系统 Chrome")
        except Exception as e:
            print("系统 Chrome 失败(%s)，用自带 chromium" % e)
            browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        # 等前端 bootstrap 拉完配置（state.models 等），否则模型总台是 0 个
        wait_data(page, 6)

        # ---- 模态 ----
        print("\n[模态面板]")
        # 需要打开后触发异步加载的面板 -> 对应的 JS 刷新调用
        POST_OPEN = {
            "12_conv_manage": "openConvManage()",
            "13_idx": "loadIdxRepos()",
            "23_usage": "openUsageModal()",
            "22_trace": "refreshTraceList()",
            "11_model_dash": "renderModelDashGrid()",
            "14_mcp": "loadMcpServers()",
            "20_skill": "loadSkills()",
            "19_sched": "loadSched()",
            "18_rule": "loadRules()",
            "21_slash": "loadSlashCommands()",
            "25_whitelist": "loadWhitelist()",
            "24_wf": "loadWorkflows()",
        }
        for name, mid, desc in MODALS:
            try:
                ok = page.evaluate(
                    """(id)=>{var e=document.getElementById(id);if(!e)return false;
                       e.hidden=false;return !e.hidden;}""",
                    mid,
                )
                if not ok:
                    print("  [跳过]", name, "找不到", mid)
                    continue
                # 模型总台：先把 config 里的模型灌进前端 state，再渲染
                if name == "11_model_dash":
                    page.evaluate(
                        """async()=>{try{
                           const r=await fetch('/api/config');const j=await r.json();
                           if(window.state){state.models=j.models||[];
                             state.activeModelId=j.active_model_id||'';
                             state.modelRateBaseId=j.model_rate_base_id||'auto';}
                           if(window.renderModelDashGrid)renderModelDashGrid();
                        }catch(e){}}"""
                    )
                if name in POST_OPEN:
                    call(page, POST_OPEN[name])
                wait_data(page, 3.0)
                shot(page, name, desc)
                page.evaluate(
                    """(id)=>{var e=document.getElementById(id);if(e)e.hidden=true;}""", mid
                )
                time.sleep(0.4)
            except Exception as e:
                print("  [失败]", name, repr(e)[:100])

        # 回主界面
        page.evaluate("""()=>{document.querySelectorAll('.modal').forEach(m=>m.hidden=true);
                            document.querySelectorAll('[class*=overlay]').forEach(o=>o.hidden=true);}""")
        time.sleep(0.5)

        # ---- 侧栏 tab ----
        print("\n[侧栏面板]")
        TAB_REFRESH = {
            "ports": "loadPorts && loadPorts()",
            "tasks": "loadTasks && loadTasks()",
            "timeline": "loadCheckpoints && loadCheckpoints()",
            "tools": "loadMcpServers && loadMcpServers()",
            "git": "loadGit && loadGit()",
            "files": "loadFileTree && loadFileTree()",
        }
        for name, tab, desc in TABS:
            try:
                found = page.evaluate(
                    """(t)=>{var el=document.querySelector('.rp-tab[data-tab="'+t+'"]');
                       if(!el)return false;el.click();return true;}""",
                    tab,
                )
                if not found:
                    print("  [跳过]", name, "找不到 tab", tab)
                    continue
                fn = TAB_REFRESH.get(tab)
                if fn:
                    call(page, fn)
                wait_data(page, 3.0)

                # 终端：真实敲一条命令，让截图有内容
                if tab == "terminal":
                    try:
                        inp = page.query_selector("#termInput")
                        if inp:
                            inp.fill("git log --oneline -5")
                            inp.press("Enter")
                            time.sleep(3.5)
                    except Exception as e:
                        print("   (终端命令注入失败:", repr(e)[:60], ")")

                shot(page, name, desc)
            except Exception as e:
                print("  [失败]", name, repr(e)[:100])

        # ---- 微信助手设置页（独立页面，非主界面模态）----
        print("\n[微信设置页]")
        try:
            page.goto(URL.rstrip("/") + "/static/wechat_setup.html",
                      wait_until="domcontentloaded", timeout=30000)
            wait_data(page, 4.0)
            shot(page, "40_wechat_setup", "微信助手接入设置（企业微信）")
        except Exception as e:
            print("  [失败] 40_wechat_setup", repr(e)[:100])

        browser.close()
    print("\n完成，输出目录:", OUT)


if __name__ == "__main__":
    main()

"""Flask server for the local AI coding client (Agent Studio).

2026-09-23 blueprint 化拆分：全部业务路由按域迁入 webapp/routes_*.py，
共享状态与核心 helper 迁入 webapp/state.py。本文件只保留 app 创建、
静态资源、健康检查、blueprint 注册与启动流程，行为与拆分前完全一致
（拆分前后 GET 路由基线逐条比对通过）。

向后兼容：历史测试/外部脚本通过 server.X 直接访问的符号在此 re-export；
server.config 用模块 property 委托到 S.config——读写字都与拆分前一致
（_test_config_hotupdate 会做 server.config = ... 整体赋值恢复现场）。
"""
import os
import sys as _sys
import types as _types

from flask import Flask, request, jsonify, Response, send_from_directory

import agent.runstate as runstate
import agent.substate as substate

from webapp import state as S
from webapp import routes_config, routes_conv, routes_ai, routes_chat, routes_debug
from webapp import routes_notify, routes_fs, routes_mcp, routes_workflow
from webapp import routes_git, routes_skills, routes_terminal, routes_tasks
from webapp import routes_code, routes_compact, routes_ports, routes_diff
from webapp import routes_trace, routes_automation, routes_misc, routes_wechat

app = Flask(__name__, static_folder=None)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

# ── 向后兼容 re-export（历史测试直接引用 server.X）──────────────────
from webapp.state import (  # noqa: F401
    ABORT, ACTIVE_TURNS, BG_TURNS, BASE_DIR, CONFIG_PATH, CONV_DIR,
    DATA_DIR, INJECT, MAX_INJECT_CHARS, NOTIFY_LOCK, NOTIFY_QUEUES,
    PENDING, PLAN_APPROVAL, READONLY_TOOLS, TRASH_DIR,
    _CONV_ID_RE, _LOCK, _MAIN_CFG_KEYS, _MASK_PREFIX,
    _as_bool, _build_fallback_cfgs, _default_config, _log, _mask_config,
    _mask_key_value, _norm_dir_key, _register_turn, _resolve_active_main,
    _resolve_in_project, _safe_project_dir, _trash, _unmask_config,
    _unregister_turn, conv_path, list_conversations, load_config,
    load_conversation, new_conversation, notify_all, save_config,
    save_conversation,
)
from webapp.routes_ai import _fim_url, _fim_wanted, _opt_len_limit  # noqa: F401


class _ServerModule(_types.ModuleType):
    """server.config / server.CONFIG_PATH 读写全量委托 S，
    保持拆分前语义（历史测试用 mock.patch.object 打这两个补丁）。"""

    @property
    def config(self):
        return S.config

    @config.setter
    def config(self, v):
        S.config = v

    @config.deleter
    def config(self):
        pass  # mock.patch 退出时 delattr 需要 deleter 存在

    @property
    def CONFIG_PATH(self):
        return S.CONFIG_PATH

    @CONFIG_PATH.setter
    def CONFIG_PATH(self, v):
        S.CONFIG_PATH = v

    @CONFIG_PATH.deleter
    def CONFIG_PATH(self):
        pass

    @property
    def CONV_DIR(self):
        return S.CONV_DIR

    @CONV_DIR.setter
    def CONV_DIR(self, v):
        S.CONV_DIR = v

    @CONV_DIR.deleter
    def CONV_DIR(self):
        pass

    @property
    def DATA_DIR(self):
        return S.DATA_DIR

    @DATA_DIR.setter
    def DATA_DIR(self, v):
        S.DATA_DIR = v

    @DATA_DIR.deleter
    def DATA_DIR(self):
        pass

    @property
    def TRASH_DIR(self):
        return S.TRASH_DIR

    @TRASH_DIR.setter
    def TRASH_DIR(self, v):
        S.TRASH_DIR = v

    @TRASH_DIR.deleter
    def TRASH_DIR(self):
        pass


_sys.modules[__name__].__class__ = _ServerModule

@app.after_request
def no_cache(resp):
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp

@app.route("/")
def index():
    resp = send_from_directory(BASE_DIR, "index.html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp

@app.route("/static/<path:path>")
def static_files(path):
    resp = send_from_directory(os.path.join(BASE_DIR, "static"), path)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp

@app.route("/api/health")
def health():
    return jsonify({"ok": True})

# ── blueprint 注册 ──────────────────────────────────────────────────
for _m in (routes_config, routes_conv, routes_ai, routes_chat, routes_debug,
           routes_notify, routes_fs, routes_mcp, routes_workflow,
           routes_git, routes_skills, routes_terminal, routes_tasks,
           routes_code, routes_compact, routes_ports, routes_diff,
           routes_trace, routes_automation, routes_misc, routes_wechat):
    app.register_blueprint(_m.bp)

if __name__ == "__main__":
    routes_wechat.init_wechat_bridge()
    # ── 启动即扫描：上一进程留下的 running 记录一律算被中断 ──
    # 少了这一步，用户永远看不到"上次有个任务没跑完"——那些进度就真的白丢了。
    # 失败只打印不中断：运行态是辅助信息，不能因为它挡住服务启动。
    try:
        _orphans = runstate.scan_interrupted(mark=True)
        if _orphans:
            print("[runstate] 上次有 %d 个任务没跑完，已标记为 interrupted" % len(_orphans))
        runstate.prune()
    except Exception as _e:
        print("[runstate] 启动扫描失败（不影响服务）: %s" % _e)
    # ── 子任务检查点同样处理：上一进程跑着的子 Agent 一律算被中断 ──
    # 少了这步，主任务 resume 时看不到"上次派出去的子任务做到哪了"，
    # 续跑就会把已跑 20 轮的子任务从零重做。
    try:
        _sub_orphans = substate.scan_interrupted(mark=True)
        if _sub_orphans:
            print("[substate] 上次有 %d 个子任务没跑完，已标记为 interrupted" % len(_sub_orphans))
        substate.prune()
    except Exception as _e:
        print("[substate] 启动扫描失败（不影响服务）: %s" % _e)
    # ── 对话历史启动备份（2026-09-23）：conversations/ 是唯一零冗余的核心数据 ──
    # 后台线程执行，不阻塞启动；失败只打印（"没有备份"退回现状）。
    try:
        from agent import backup as _backup
        _backup.startup_backup(S.DATA_DIR, keep=int(
            (S.config.get("agent") or {}).get("backup_keep", 5) or 5))
    except Exception as _e:
        print("[backup] 启动备份初始化失败（不影响服务）: %s" % _e)
    host = S.config.get("server", {}).get("host", "127.0.0.1")
    port = int(S.config.get("server", {}).get("port", 8999))
    app.run(host=host, port=port, threaded=True, debug=False)

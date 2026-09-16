"""会话列表的 project_dir 归一化测试。

背景（2026-09-16 实测踩到）：`list_conversations` 原先用 `c.get("project_dir") == project_dir`
直接比较字符串。会话文件里的路径可能来自不同来源，分隔符/大小写/尾斜杠不一致时
（`C:/a/b` vs `C:\\a\\b`）整个会话会被**静默漏掉**，表现为"聊过的东西不见了"，
极难排查。微信助手场景尤其危险：桥接新建的会话一旦被漏掉，用户就以为
"它像另一个进程在跑、本机看不到"。

本测试直接测真代码（import server），并临时把 CONV_DIR 指向沙箱目录。
"""
import importlib
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS", name)
    else:
        FAIL += 1
        FAILURES.append(name + ((" | " + str(detail)) if detail else ""))
        print("  FAIL", name, ("| " + str(detail)) if detail else "")


def _load_server_module():
    """import server 但不跑 app.run（server.py 顶层不启动服务，安全）。

    server.py 会读 CONFIG_PATH 等模块级常量；若导入失败则跳过本测试（fail-loud）。
    """
    os.environ.setdefault("AGENTSTUDIO_TEST", "1")
    mod = importlib.import_module("server")
    return mod


def main():
    srv = _load_server_module()

    # ---- 0) _as_bool 严格解析（"false" 绝不能变成 True） ----
    print("0. _as_bool 严格解析")
    ab = getattr(srv, "_as_bool", None)
    check("server 里有 _as_bool", ab is not None)
    if ab:
        check('bool("false") 这类坑必须判为 False', ab("false") is False, repr(ab("false")))
        check("真正的 True 仍判为 True", ab(True) is True)
        check('字符串 "true" 判为 True', ab("true") is True)
        check("None / 空串 / 垃圾值判为 False",
              ab(None) is False and ab("") is False and ab("xx") is False)

    # ---- 1) _norm_dir_key 本身 ----
    print("1. _norm_dir_key 归一化")
    k = srv._norm_dir_key
    check("正斜杠与反斜杠归一为同一个键",
          k("C:/Users/x/proj") == k("C:\\Users\\x\\proj"),
          "%r vs %r" % (k("C:/Users/x/proj"), k("C:\\Users\\x\\proj")))
    check("尾斜杠不影响", k("C:\\Users\\x\\proj\\") == k("C:\\Users\\x\\proj"))
    check("大写不影响（Windows 路径大小写不敏感）",
          k("C:\\Users\\X\\PROJ") == k("C:\\Users\\x\\proj"))
    check("空值返回空串", k("") == "" and k(None) == "")
    check("不同目录不会误判为相同",
          k("C:\\Users\\x\\proj") != k("C:\\Users\\x\\proj2"))

    # ---- 2) list_conversations 用沙箱会话目录 ----
    print("2. list_conversations 跨分隔符仍能找到会话")
    tmp = tempfile.mkdtemp()
    old_dir = srv.CONV_DIR
    try:
        srv.CONV_DIR = tmp
        pd_backslash = "C:\\Users\\x\\proj"
        pd_slash = "C:/Users/x/proj"
        now = time.time()
        # 会话文件里存的是正斜杠版本（不同来源写入的真实情况）
        conv = {"id": "aaa111", "title": "手机侧会话",
                "project_dir": pd_slash, "messages": [],
                "created_at": now, "updated_at": now, "via": "wechat"}
        with open(os.path.join(tmp, "aaa111.json"), "w", encoding="utf-8") as f:
            json.dump(conv, f, ensure_ascii=False)

        # 查询用反斜杠版本（config 里就是这种）——原先这里会漏掉
        got = srv.list_conversations(pd_backslash)
        check("分隔符不同也能列出该会话", len(got) == 1, "got=%d" % len(got))
        check("via 字段在返回里保留",
              bool(got) and got[0].get("via") == "wechat")

        got2 = srv.list_conversations(pd_slash)
        check("反向（查询用正斜杠）同样能列出", len(got2) == 1)

        # 干扰项：别的项目目录的会话不应被带出来
        other = {"id": "bbb222", "title": "别的项目",
                 "project_dir": "D:\\other\\place", "messages": [],
                 "created_at": now, "updated_at": now}
        with open(os.path.join(tmp, "bbb222.json"), "w", encoding="utf-8") as f:
            json.dump(other, f, ensure_ascii=False)
        got3 = srv.list_conversations(pd_backslash)
        check("不相关的项目目录不会被列出", len(got3) == 1,
              "got ids=%s" % [c["id"] for c in got3])

        # 排序：updated_at 降序
        newer = {"id": "ccc333", "title": "更新的",
                 "project_dir": pd_backslash, "messages": [],
                 "created_at": now, "updated_at": now + 100}
        with open(os.path.join(tmp, "ccc333.json"), "w", encoding="utf-8") as f:
            json.dump(newer, f, ensure_ascii=False)
        got4 = srv.list_conversations(pd_backslash)
        check("按 updated_at 降序（最新在前）",
              len(got4) == 2 and got4[0]["id"] == "ccc333",
              [c["id"] for c in got4])

        # 坏文件不应让整个列表崩掉
        with open(os.path.join(tmp, "broken.json"), "w", encoding="utf-8") as f:
            f.write("{ this is not json")
        got5 = srv.list_conversations(pd_backslash)
        check("损坏的会话文件被跳过且不抛异常", len(got5) == 2)

        # ---- 3) /api/conversations?scope=all 跨项目只带出手机会话 ----
        # 用户报"点击电脑的对话框不显示"：手机侧会话固定挂在 default_project_dir
        # 名下，用户切了项目后按 project_dir 查就查不到它。scope=all 是补救通道，
        # 必须只带手机侧（via=wechat）的，不能把别项目的普通对话也灌进来。
        print("3. /api/conversations?scope=all 跨项目只带手机侧会话")
        client = srv.app.test_client()
        r = client.get("/api/conversations?scope=all")
        check("scope=all 返回 200", r.status_code == 200, r.status_code)
        data = r.get_json() or {}
        ids = [c["id"] for c in (data.get("conversations") or [])]
        check("带出 via=wechat 的会话", "aaa111" in ids, ids)
        check("不带出别的项目的普通对话（bbb222 无 via）", "bbb222" not in ids, ids)
        check("返回项带 via 字段",
              all("via" in c for c in (data.get("conversations") or [])))

        # 对照：按 project_dir 查另一个项目时看不到手机会话（这正是 bug 的现场）
        r2 = client.get("/api/conversations?project_dir=" + "D:\\other\\place")
        ids2 = [c["id"] for c in ((r2.get_json() or {}).get("conversations") or [])]
        check("按别的 project_dir 查确实看不到手机侧会话（bug 现场）",
              "aaa111" not in ids2, ids2)
    finally:
        srv.CONV_DIR = old_dir

    # ---- 4) /api/wechat/config 能存下"放开破坏性操作"与可选项目 ----
    # 2026-09-16：用户要求手机侧放开操作权限 + 能切换项目。这两个开关是"运行时
    # 改、立刻生效"的，必须确认接口真的写进 config 且做了类型收敛（否则前端传个
    # 字符串 "false" 会被当成 True，等于悄悄放开破坏性操作 —— 这类 bug 极危险）。
    print("4. /api/wechat/config 写 open_destructive / projects")
    cfg_path = getattr(srv, "CONFIG_PATH", None)
    if not cfg_path:
        check("测试环境能找到 CONFIG_PATH", False, "跳过本段")
    else:
        import shutil
        bak = None
        if os.path.exists(cfg_path):
            bak = cfg_path + ".testbak"
            shutil.copy2(cfg_path, bak)
        try:
            client = srv.app.test_client()
            r = client.post("/api/wechat/config",
                            json={"open_destructive": True,
                                  "projects": [tmp, "   ", 123, "C:\\no_such_zz_55"]})
            check("POST 返回 200", r.status_code == 200, r.status_code)
            with open(cfg_path, encoding="utf-8-sig") as f:
                saved = json.load(f)
            wcfg = saved.get("wechat") or {}
            check("open_destructive 被持久化为 True",
                  wcfg.get("open_destructive") is True, wcfg.get("open_destructive"))
            check("projects 只留下真实存在的目录（过滤空串/非字符串/不存在）",
                  wcfg.get("projects") == [tmp],
                  wcfg.get("projects"))

            # 类型收敛：传字符串不能变成 True
            r2 = client.post("/api/wechat/config", json={"open_destructive": "false"})
            with open(cfg_path, encoding="utf-8-sig") as f:
                saved2 = json.load(f)
            got2 = (saved2.get("wechat") or {}).get("open_destructive")
            check('传字符串 "false" 不会被当成 True（类型收敛）', got2 is False,
                  "实际 %r" % (got2,))
        finally:
            if bak and os.path.exists(bak):
                shutil.move(bak, cfg_path)

    print("=" * 60)
    print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
    if FAILURES:
        print("失败项:")
        for x in FAILURES:
            print("   -", x)
    print("=" * 60)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

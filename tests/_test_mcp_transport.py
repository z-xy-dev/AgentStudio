# -*- coding: utf-8 -*-
"""MCP 传输层：stdio 之外新增 http（Streamable HTTP）与 sse（旧版 HTTP+SSE）。

全部用 fake requests，不联网、不起子进程。
"""
import os
import sys
import json
import threading
import tempfile

# 以本文件所在目录为项目根（仓库可被 clone 到任意路径）
# 本文件在 tests/ 下，仓库根是它的上一级
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import mcp_client as mc
from agent.mcp_client import MCPServerClient, normalize_server_cfg

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  FAIL  " + name + ("  -> " + str(extra) if extra else ""))

# ---------------- fake requests ----------------
class FakeResp:
    def __init__(self, json_data=None, lines=None, headers=None, status=200):
        self._json = json_data
        self._lines = list(lines or [])
        self.headers = headers or {}
        self.status_code = status
        self.closed = False

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def iter_lines(self, decode_unicode=True):
        for ln in self._lines:
            yield ln

    def close(self):
        self.closed = True

class FakeRequests:
    def __init__(self, handler=None, get_resp=None):
        self.handler = handler
        self.get_resp = get_resp
        self.posts = []      # [(url, body_dict, headers)]
        self.gets = []

    def post(self, url, json=None, headers=None, timeout=None, stream=False, proxies=None):
        self.posts.append((url, json, headers or {}))
        if self.handler is None:
            return FakeResp({})
        return self.handler(json)

    def get(self, url, headers=None, stream=False, timeout=None, proxies=None):
        self.gets.append((url, headers or {}))
        return self.get_resp if self.get_resp is not None else FakeResp({})

def sse_lines(obj):
    """把一条 JSON-RPC 响应包装成 SSE 流（含空行和无关事件，测过滤）。"""
    return ["event: message", "data: " + json.dumps(obj), "", ": keepalive", ""]

print("== 1. 配置归一化（旧配置必须仍是 stdio） ==")
c = normalize_server_cfg({"command": "npx", "args": ["-y", "x"]})
check("只有 command → stdio（旧行为不变）", c["transport"] == "stdio", c["transport"])
c = normalize_server_cfg({"url": "https://x/mcp"})
check("只有 url → 默认 http", c["transport"] == "http", c["transport"])
check("显式 sse 生效", normalize_server_cfg({"transport": "sse", "url": "u"})["transport"] == "sse")
check("别名 streamable_http → http",
      normalize_server_cfg({"transport": "streamable_http", "url": "u"})["transport"] == "http")
check("别名 http_sse → sse",
      normalize_server_cfg({"transport": "http_sse", "url": "u"})["transport"] == "sse")
check("既无 command 也无 url → transport 为空（不可用）",
      normalize_server_cfg({})["transport"] == "")
check("stdio 默认超时 10s", normalize_server_cfg({"command": "n"})["timeout"] == 10)
check("★ http 默认超时放宽到 30s（远程调用 10s 太紧）",
      normalize_server_cfg({"url": "u"})["timeout"] == 30)
check("非法 timeout 回退默认值", normalize_server_cfg({"url": "u", "timeout": "abc"})["timeout"] == 30)

print("\n== 2. JSON-RPC 响应提取 ==")
check("取 result", MCPServerClient._extract_msg({"id": 1, "result": {"a": 1}}) == {"a": 1})
check("error 统一成 _error",
      MCPServerClient._extract_msg({"id": 1, "error": {"code": -1}}) == {"_error": {"code": -1}})
check("非 dict 返回 None", MCPServerClient._extract_msg("oops") is None)
check("空 dict 返回 None", MCPServerClient._extract_msg({}) is None)

print("\n== 3. 传输参数校验（不联网） ==")
_old_req = mc._requests
try:
    mc._requests = None
    c = MCPServerClient("x", transport="sse", url="https://x/sse")
    res = c.start()
    check("sse 缺少 requests 库时给出可读错误（不崩）",
          res[0] is False and "requests" in str(res[1]), res)
    c = MCPServerClient("x", transport="http", url="")
    res = c.start()
    check("http 缺 url → 明确报错", res[0] is False and "url" in str(res[1]), res)
finally:
    mc._requests = _old_req

c = MCPServerClient("x", transport="stdio", command="")
res = c.start()
check("stdio 无 command → 启动失败但不抛异常", res[0] is False, res)

c = MCPServerClient("x", transport="weird", url="https://x")
res = c.start()
check("未知 transport → 明确报错", res[0] is False and "不支持" in str(res[1]), res)

print("\n== 4. Streamable HTTP 端到端（fake requests） ==")
_fake = None

def _handler(body):
    mid = body.get("id")
    method = body.get("method")
    if method == "initialize":
        return FakeResp({"jsonrpc": "2.0", "id": mid, "result": {"serverInfo": {"name": "demo"}}},
                        headers={"Mcp-Session-Id": "sess-42"})
    if method == "tools/list":
        return FakeResp({"jsonrpc": "2.0", "id": mid,
                         "result": {"tools": [{"name": "echo", "description": "回显",
                                               "inputSchema": {"type": "object"}}]}})
    if method == "tools/call":
        return FakeResp({"jsonrpc": "2.0", "id": mid,
                         "result": {"content": [{"type": "text", "text": "pong"}]}})
    return FakeResp({"jsonrpc": "2.0", "id": mid, "result": {}})

_old_req = mc._requests
try:
    _fake = FakeRequests(handler=_handler)
    mc._requests = _fake
    cli = MCPServerClient("demo", transport="http", url="https://example.com/mcp",
                          headers={"Authorization": "Bearer tok"})
    started, msg = cli.start()
    check("initialize 成功", started is True, msg)
    check("★ 记住了服务端下发的 Mcp-Session-Id", cli.session_id == "sess-42", cli.session_id)
    second_headers = _fake.posts[1][2] if len(_fake.posts) > 1 else {}
    check("后续请求带上 Mcp-Session-Id", second_headers.get("Mcp-Session-Id") == "sess-42",
          second_headers)
    check("自定义请求头透传", second_headers.get("Authorization") == "Bearer tok", second_headers)

    tools = cli.list_tools()
    check("tools/list 解析出工具列表", len(tools) == 1 and tools[0]["name"] == "echo", tools)
    check("工具列表有缓存（第二次不重复请求）",
          cli.list_tools() is tools and len(_fake.posts) == 3, len(_fake.posts))

    res = cli.call_tool("echo", {"a": 1})
    check("tools/call 返回 content", res["content"][0]["text"] == "pong", res)

    # SSE 形态的响应（Streamable HTTP 允许服务端用 text/event-stream 回）
    def _sse_handler(body):
        return FakeResp(lines=sse_lines({"jsonrpc": "2.0", "id": body.get("id"),
                                         "result": {"streamed": True}}),
                        headers={"Content-Type": "text/event-stream"})
    _fake.handler = _sse_handler
    r = cli._send_request("tools/call", {"name": "echo"})
    check("★ 响应是 SSE 流时也能正确解析", r == {"streamed": True}, r)

    # 网络异常要转成可读错误，不能让 agent 崩
    def _boom(body):
        raise RuntimeError("connection refused")
    _fake.handler = _boom
    r = cli._send_request("tools/call", {"name": "echo"})
    check("请求异常 → 转成 _error 而不是抛出",
          isinstance(r, dict) and "_error" in r, r)
    check("错误信息里带上原因", "connection refused" in json.dumps(r, ensure_ascii=False), r)
finally:
    mc._requests = _old_req

print("\n== 5. 旧版 SSE 传输（GET 建流 + POST 投递） ==")
cli = MCPServerClient("legacy", transport="sse", url="https://example.com/sse")
store = {}
evt = threading.Event()
cli._pending[7] = (evt, store)
cli._resp = FakeResp(lines=[
    "event: endpoint",
    "data: /messages?session_id=abc",
    "",
    "event: message",
    'data: {"jsonrpc":"2.0","id":7,"result":{"hi":1}}',
    "",
])
cli._sse_read_loop()
check("★ 从流里解析出 endpoint（相对路径补全成绝对地址）",
      cli.endpoint == "https://example.com/messages?session_id=abc", cli.endpoint)
check("endpoint 就绪信号已置位", cli._endpoint_ready.is_set())
check("★ 流里的 JSON-RPC 响应唤醒了等待方", store.get("result") == {"hi": 1}, store)
check("等待事件已被触发", evt.is_set())

print("\n== 6. 连接存活与自动重连 ==")
mc._requests = FakeRequests(handler=_handler)
try:
    tmp = tempfile.mkdtemp()
    mgr = mc.MCPManager(tmp)
    mgr._loaded = True
    mgr._config = {
        "remote": {"transport": "http", "url": "https://example.com/mcp"},
        "broken": {"command": "definitely-not-a-real-command-xyz"},
    }
    srv = mgr._get_or_start_server("remote")
    check("http 服务器能建起来", srv is not None and srv._connected)
    check("同一个实例被复用（不重复建连接）", mgr._get_or_start_server("remote") is srv)
    srv._connected = False     # 模拟"连不上了"
    srv2 = mgr._get_or_start_server("remote")
    check("★ 连接断了会重连（拿到新实例）", srv2 is not None and srv2 is not srv)
    check("配置里缺 command 的项不会硬启动", mgr._get_or_start_server("broken") is None)

    info = {s["name"]: s for s in mgr.list_servers()}
    check("list_servers 带 transport 字段", info["remote"]["transport"] == "http", info)
    check("★ list_servers 带 status 字段（前端之前读不到，一直是空）",
          info["remote"]["status"] in ("connected", "disconnected"), info["remote"])
    check("list_servers 仍保留 connected 字段（向后兼容）", "connected" in info["remote"])
finally:
    mc._requests = _old_req

print("\n== 7. 配置热更新（加了要能立刻看到） ==")
tmp2 = tempfile.mkdtemp()
cfg_path = os.path.join(tmp2, ".agentstudio")
os.makedirs(cfg_path, exist_ok=True)
with open(os.path.join(cfg_path, "mcp_servers.json"), "w", encoding="utf-8") as f:
    json.dump({"servers": {"a": {"command": "npx"}}}, f)

mgr2 = mc.MCPManager(tmp2)
names1 = [s["name"] for s in mgr2.list_servers()]
check("初始读到 1 个服务器", names1 == ["a"], names1)

# 模拟 server.py 的 add：写盘 + reload
servers = mc.load_mcp_config(tmp2)
servers["b"] = normalize_server_cfg({"transport": "http", "url": "https://b/mcp"})
mc.save_mcp_config(tmp2, servers)
names_before = [s["name"] for s in mgr2.list_servers()]
check("★ 不 reload 时读到的还是旧配置（这正是之前的 bug 表现）",
      names_before == ["a"], names_before)
mgr2.reload()
names_after = sorted(s["name"] for s in mgr2.list_servers())
check("reload 后能看到新加的服务器", names_after == ["a", "b"], names_after)
b_info = [s for s in mgr2.list_servers() if s["name"] == "b"][0]
check("新加的服务器 transport 正确", b_info["transport"] == "http", b_info)

# 删除后 reload
servers = mc.load_mcp_config(tmp2)
del servers["a"]
mc.save_mcp_config(tmp2, servers)
mgr2.reload()
names_del = [s["name"] for s in mgr2.list_servers()]
check("删除后 reload 立刻生效", names_del == ["b"], names_del)
check("reload 会停掉旧连接", mgr2._servers == {}, mgr2._servers)

print("\n== 8. ★ stdio 编码回归（真实子进程，本文件唯一一处） ==")
# 血泪案例 2026-09-15：run_with_log.py 给服务设了 PYTHONIOENCODING=utf-8，MCP 子进程
# 继承后按 UTF-8 写中文 JSON，而父进程 Popen 默认按系统 ANSI(cp936) 读 → 解码失败被
# json.loads 静默吞掉 → tools/list 10s 超时返回空列表（initialize 纯 ASCII 所以显示
# "已连接"，极具迷惑性）。修复：Popen 显式 encoding="utf-8" + 给子进程也设 PYTHONIOENCODING。
MINI_SRV = "\n".join([
    "import json, sys",
    "for line in sys.stdin:",
    "    line = line.strip()",
    "    if not line:",
    "        continue",
    "    req = json.loads(line)",
    "    if req.get('id') is None:",
    "        continue",
    "    m = req.get('method')",
    "    if m == 'initialize':",
    "        result = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},",
    "                  'serverInfo': {'name': 'mini-enc', 'version': '1.0.0'}}",
    "    elif m == 'tools/list':",
    "        result = {'tools': [{'name': 'chinese_tool',",
    "                             'description': '掷骰子·中文描述·圆圈测试',",
    "                             'inputSchema': {'type': 'object', 'properties': {}}}]}",
    "    else:",
    "        result = {}",
    "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': result},",
    "                                ensure_ascii=False) + chr(10))",
    "    sys.stdout.flush()",
])
tmp3 = tempfile.mkdtemp()
srv_path = os.path.join(tmp3, "mini_server.py")
with open(srv_path, "w", encoding="utf-8") as f:
    f.write(MINI_SRV)

enc_client = MCPServerClient(
    "enc-test", command=sys.executable, args=[srv_path],
    env={"PYTHONIOENCODING": "utf-8"},  # 模拟 run_with_log.py 注入的服务环境
    cwd=tmp3,
)
try:
    ok_start, msg_start = enc_client.start()
    check("mini server 握手成功", ok_start, msg_start)
    pipe_enc = getattr(enc_client.proc.stdout, "encoding", "")
    check("★ 父进程读管道必须显式 utf-8（不能再跟系统 ANSI 走）",
          pipe_enc.lower().replace("-", "") == "utf8", pipe_enc)
    tools = enc_client.list_tools()
    check("★ 含中文的 tools/list 不再超时返回空", len(tools) == 1, tools)
    if tools:
        check("中文描述完整无乱码", tools[0]["description"] == "掷骰子·中文描述·圆圈测试",
              tools[0]["description"])
finally:
    enc_client.stop()

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

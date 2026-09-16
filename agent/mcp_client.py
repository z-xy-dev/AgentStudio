"""
MCP (Model Context Protocol) Client

支持三种传输：
  - stdio：本地子进程，JSON-RPC 走 stdin/stdout（默认，向后兼容）
  - http ：Streamable HTTP（2025-03-26），POST 到 url，响应 JSON 或 SSE 流
  - sse  ：旧版 HTTP+SSE（2024-11-05），GET url 建流拿 endpoint，再 POST 发请求

从 .agentstudio/mcp_servers.json 读取配置。
MCP 协议参考：https://modelcontextprotocol.io/
"""
import os
import json
import subprocess
import threading
import time
import uuid
from collections import defaultdict

try:  # http / sse 传输需要 requests；stdio 不需要，缺失时延迟报错
    import requests as _requests
except ImportError:  # pragma: no cover
    _requests = None

# 远程 MCP 一次工具调用可能要联网、跑查询，10s 太紧；本地 stdio 保持 10s
DEFAULT_TIMEOUT = {"stdio": 10, "http": 30, "sse": 30}


MCP_CONFIG_FILE = os.path.join(".agentstudio", "mcp_servers.json")


def load_mcp_config(project_dir):
    """Load MCP server configuration from .agentstudio/mcp_servers.json.

    Expected format:
    {
        "servers": {
            "server-name": {
                # stdio（默认）
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path"],
                "env": {"SOME_VAR": "value"},

                # 或者远程：http / sse
                "transport": "http",           // 可省略：有 url 时按 http 处理
                "url": "https://mcp.example.com/mcp",
                "headers": {"Authorization": "Bearer xxx"},
                "proxy": "http://127.0.0.1:10808",
                "timeout": 30
            }
        }
    }
    """
    config_path = os.path.join(project_dir, MCP_CONFIG_FILE)
    if not os.path.isfile(config_path):
        return {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("servers", {}) or {}
    except Exception:
        return {}


def normalize_server_cfg(cfg):
    """补齐 transport / timeout 等字段，并做基本校验。

    没写 transport 时按配置形状推断：有 url → http，有 command → stdio。
    旧配置（只有 command/args/env）由此自动保持 stdio 行为，不会变。
    """
    cfg = dict(cfg or {})
    transport = str(cfg.get("transport") or "").strip().lower()
    if not transport:
        if cfg.get("url"):
            transport = "http"
        elif cfg.get("command"):
            transport = "stdio"
        else:
            transport = ""
    if transport in ("streamable_http", "streamable-http", "http+"):
        transport = "http"
    if transport in ("http_sse", "http-sse", "sse+"):
        transport = "sse"
    cfg["transport"] = transport
    try:
        cfg["timeout"] = int(cfg.get("timeout") or DEFAULT_TIMEOUT.get(transport, 10))
    except Exception:
        cfg["timeout"] = DEFAULT_TIMEOUT.get(transport, 10)
    return cfg


def save_mcp_config(project_dir, servers):
    """Save MCP server configuration."""
    config_dir = os.path.join(project_dir, ".agentstudio")
    os.makedirs(config_dir, exist_ok=True)
    config_path = os.path.join(config_dir, "mcp_servers.json")
    try:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump({"servers": servers}, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


class MCPServerClient:
    """Client for a single MCP server (stdio / http / sse transport)."""

    def __init__(self, name, command=None, args=None, env=None, cwd=None,
                 transport="stdio", url=None, headers=None, proxy=None, timeout=None):
        self.name = name
        self.transport = (transport or "stdio").strip().lower()
        # stdio
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.cwd = cwd
        self.proc = None
        # http / sse
        self.url = url or ""
        self.headers = dict(headers or {})
        self.proxy = proxy or ""
        self.timeout = int(timeout or DEFAULT_TIMEOUT.get(self.transport, 10))
        self.session_id = ""
        self.endpoint = ""              # sse 传输下由服务端下发的 POST 地址
        self._endpoint_ready = threading.Event()
        self._resp = None               # sse 的 GET 长连接响应
        # 公共
        self._lock = threading.Lock()
        self._pending = {}  # request_id -> threading.Event + result
        self._request_id = 0
        self._reader_thread = None
        self._stderr_thread = None
        self._connected = False
        self._tools_cache = None

    # ---------- 传输：建立 ----------
    def _open_transport(self):
        """建立底层连接。返回 (True, None) 或 (False, 错误说明)。"""
        if self.transport == "stdio":
            proc_env = os.environ.copy()
            proc_env.update(self.env)
            # ★ 编码钉死 UTF-8（MCP stdio 规范）：两端必须一致，否则中文 JSON 会乱码。
            #   血泪案例（2026-09-15）：run_with_log.py 给服务设了 PYTHONIOENCODING=utf-8，
            #   子进程（MCP server）按 UTF-8 写，而 Popen 默认按系统 ANSI(cp936) 读，
            #   tools/list 响应里的中文全部解码失败 → json 静默丢弃 → 10s 超时返回空列表，
            #   但 initialize 是纯 ASCII 所以"连接成功"，极具迷惑性。
            proc_env["PYTHONIOENCODING"] = "utf-8"
            try:
                self.proc = subprocess.Popen(
                    [self.command] + self.args,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=proc_env, cwd=self.cwd,
                    text=True, bufsize=1,
                    encoding="utf-8", errors="replace",
                )
            except Exception as e:
                return False, f"Failed to start MCP server: {e}"
            self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
            self._reader_thread.start()
            # stderr 必须有人读，否则话痨型服务器（如 npx 下载进度）撑满管道缓冲区会整体卡死
            self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
            self._stderr_thread.start()
            return True, None

        if self.transport == "sse":
            # 先校验配置，避免"配错了 url"被报成"没装 requests"
            if not self.url:
                return False, "sse 传输缺少 url 配置"
            if _requests is None:
                return False, "sse 传输需要 requests 库，当前环境未安装"
            try:
                self._resp = _requests.get(
                    self.url, headers=self._http_headers(accept_sse=True),
                    stream=True, timeout=(10, 300), proxies=self._proxies())
            except Exception as e:
                return False, f"无法连接 MCP SSE 端点: {e}"
            if getattr(self._resp, "status_code", 0) >= 400:
                return False, f"MCP SSE 端点返回 HTTP {self._resp.status_code}"
            # 服务端会在流里下发 event: endpoint，拿到后才能 POST
            self._reader_thread = threading.Thread(target=self._sse_read_loop, daemon=True)
            self._reader_thread.start()
            if not self._endpoint_ready.wait(timeout=10):
                return False, "MCP SSE 端点未下发 endpoint（10s 超时）"
            return True, None

        if self.transport == "http":
            if not self.url:
                return False, "http 传输缺少 url 配置"
            if _requests is None:
                return False, "http 传输需要 requests 库，当前环境未安装"
            return True, None  # 无长连接，每次请求独立 POST

        return False, f"不支持的 MCP transport: {self.transport}"

    def _http_headers(self, accept_sse=False):
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream" if accept_sse else "application/json, text/event-stream",
        }
        for k, v in self.headers.items():
            h[str(k)] = str(v)
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def _proxies(self):
        if not self.proxy:
            return None
        return {"http": self.proxy, "https": self.proxy}

    def start(self):
        """Start the MCP server and initialize connection."""
        if self._connected:
            return True

        ok, err = self._open_transport()
        if not ok:
            return False, err

        # Send initialize request
        try:
            result = self._send_request("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "clientInfo": {"name": "agentstudio", "version": "1.0.0"},
            })
            if result is None:
                self.stop()
                return False, f"MCP initialize 超时（{self.timeout}s）"
            if isinstance(result, dict) and result.get("_error"):
                self.stop()
                return False, f"MCP initialize 失败: {result['_error']}"

            # Send initialized notification
            self._send_notification("notifications/initialized", {})
            self._connected = True
            return True, "Connected"
        except Exception as e:
            self.stop()
            return False, f"Initialize error: {e}"

    def _read_loop(self):
        """Read JSON-RPC messages from server stdout."""
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._handle_message(msg)
        except Exception:
            pass

    def _drain_stderr(self):
        """持续排空子进程 stderr，防止管道缓冲区写满导致子进程阻塞。"""
        try:
            for _ in self.proc.stderr:
                pass
        except Exception:
            pass

    def _sse_read_loop(self):
        """旧版 HTTP+SSE 传输：持续读 GET 流。

        流里先来一条 `event: endpoint` 告诉我们往哪儿 POST，之后每条
        `event: message` 就是 JSON-RPC 响应，交给 _handle_message 唤醒等待方。
        """
        event_name = ""
        try:
            for raw in self._resp.iter_lines(decode_unicode=True):
                if not raw:
                    continue
                if raw.startswith("event:"):
                    event_name = raw[6:].strip()
                    continue
                if not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if not data:
                    continue
                if event_name == "endpoint" or not self.endpoint:
                    try:
                        from urllib.parse import urljoin
                        self.endpoint = urljoin(self.url, data)
                        self._endpoint_ready.set()
                        event_name = ""
                        continue
                    except Exception:
                        pass
                try:
                    msg = json.loads(data)
                except Exception:
                    continue
                self._handle_message(msg)
        except Exception:
            pass

    def _handle_message(self, msg):
        """Handle an incoming JSON-RPC message."""
        msg_id = msg.get("id")
        if msg_id is not None and msg_id in self._pending:
            # Response to a request we made
            event, result_store = self._pending[msg_id]
            if "result" in msg:
                result_store["result"] = msg["result"]
            elif "error" in msg:
                result_store["error"] = msg["error"]
            else:
                result_store["result"] = None
            event.set()
        # Notifications from server are ignored for now (we can add logging later)

    @staticmethod
    def _extract_msg(msg):
        """从一条 JSON-RPC 响应里取 result / error（统一成 _error 字典）。"""
        if not isinstance(msg, dict):
            return None
        if "result" in msg:
            return msg["result"]
        if "error" in msg:
            return {"_error": msg["error"]}
        return None

    def _write(self, obj, timeout=None):
        """把一个 JSON-RPC 消息交给底层传输（stdio 写 stdin，sse POST）。"""
        if self.transport == "stdio":
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
            return True
        if self.transport == "sse":
            if not self.endpoint:
                raise RuntimeError("SSE endpoint 尚未就绪")
            # SSE 传输下这次 POST 只是"投递"，真正的响应从 GET 流里回来
            _requests.post(self.endpoint, json=obj, headers=self._http_headers(),
                           timeout=timeout or self.timeout, proxies=self._proxies())
            return True
        raise RuntimeError(f"transport {self.transport} 不支持 _write")

    def _http_roundtrip(self, request, timeout):
        """Streamable HTTP：一次 POST 拿回响应（可能是 JSON，也可能是 SSE 流）。"""
        try:
            resp = _requests.post(self.url, json=request, headers=self._http_headers(),
                                  timeout=timeout, stream=True, proxies=self._proxies())
        except Exception as e:
            return {"_error": {"code": -32000, "message": f"请求失败: {e}"}}
        # 服务端可能下发 session，后续请求要带回去
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if "text/event-stream" in (resp.headers.get("Content-Type") or "").lower():
            return self._read_sse_for(resp, request.get("id"))
        try:
            return self._extract_msg(resp.json())
        except Exception:
            return None

    def _read_sse_for(self, resp, want_id):
        """从 SSE 响应流里找出我们要的那条（按 JSON-RPC id 匹配）。"""
        try:
            for raw in resp.iter_lines(decode_unicode=True):
                if not raw or not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if not data:
                    continue
                try:
                    msg = json.loads(data)
                except Exception:
                    continue
                if msg.get("id") == want_id:
                    return self._extract_msg(msg)
        except Exception:
            pass
        return None

    def _send_request(self, method, params=None, timeout=None):
        """Send a JSON-RPC request and wait for response."""
        timeout = int(timeout or self.timeout or 10)
        with self._lock:
            self._request_id += 1
            req_id = self._request_id

        request = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
        }
        if params is not None:
            request["params"] = params

        # Streamable HTTP 是一问一答，直接同步往返，不必走 _pending
        if self.transport == "http":
            return self._http_roundtrip(request, timeout)

        # stdio / sse：响应由后台读线程塞进 _pending
        event = threading.Event()
        result_store = {}
        self._pending[req_id] = (event, result_store)

        try:
            self._write(request, timeout=timeout)
        except Exception:
            self._pending.pop(req_id, None)
            return None

        # Wait for response
        event.wait(timeout=timeout)
        self._pending.pop(req_id, None)

        if "result" in result_store:
            return result_store["result"]
        if "error" in result_store:
            return {"_error": result_store["error"]}
        return None

    def _send_notification(self, method, params=None):
        """Send a JSON-RPC notification (no response expected)."""
        notification = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            notification["params"] = params
        if self.transport == "http":
            try:
                _requests.post(self.url, json=notification, headers=self._http_headers(),
                               timeout=self.timeout, proxies=self._proxies())
            except Exception:
                pass
            return
        try:
            self._write(notification)
        except Exception:
            pass

    def list_tools(self):
        """List available tools from the MCP server."""
        if self._tools_cache is not None:
            return self._tools_cache

        if not self._connected:
            ok, _ = self.start()
            if not ok:
                return []

        result = self._send_request("tools/list", {})
        if result is None or isinstance(result, dict) and result.get("_error"):
            return []

        tools = result.get("tools", []) if isinstance(result, dict) else []
        self._tools_cache = tools
        return tools

    def call_tool(self, tool_name, arguments=None):
        """Call a tool on the MCP server and return the result."""
        if not self._connected:
            ok, _ = self.start()
            if not ok:
                return {"content": [{"type": "text", "text": "Error: MCP server not connected"}], "isError": True}

        result = self._send_request("tools/call", {
            "name": tool_name,
            "arguments": arguments or {},
        })

        if result is None:
            return {"content": [{"type": "text", "text": "Error: MCP tool call timed out"}], "isError": True}
        if isinstance(result, dict) and result.get("_error"):
            return {"content": [{"type": "text", "text": f"Error: {result['_error']}"}], "isError": True}

        return result

    def is_alive(self):
        """连接是否还活着。stdio 看子进程有没有退出，sse 看长连接还在不在。"""
        if not self._connected:
            return False
        if self.transport == "stdio":
            return self.proc is not None and self.proc.poll() is None
        if self.transport == "sse":
            return self._resp is not None
        return True  # http 无长连接，每次请求独立

    def stop(self):
        """Stop the MCP server / close the connection."""
        self._connected = False
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
            self._resp = None
        self.endpoint = ""
        self.session_id = ""
        self._endpoint_ready.clear()
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        self._tools_cache = None


class MCPManager:
    """Manages all configured MCP servers for a project."""

    def __init__(self, project_dir):
        self.project_dir = project_dir
        self._servers = {}  # name -> MCPServerClient
        self._config = {}
        self._loaded = False

    def _ensure_loaded(self):
        if self._loaded:
            return
        self._config = load_mcp_config(self.project_dir)
        self._loaded = True

    def reload(self):
        """配置文件被外部改动后重新加载。

        ★ 没有这个方法时，MCPManager 是模块级缓存（每个项目一个），加/删服务器后
          _config 永远是第一次读到的那份 —— 界面上"加了看不到、删了还在"，
          只能重启服务才生效。改配置后必须调它。
        """
        try:
            self.stop_all()
        except Exception:
            pass
        self._config = load_mcp_config(self.project_dir)
        self._loaded = True
        return self._config

    def get_servers_config(self):
        """Get the raw server config dict."""
        self._ensure_loaded()
        return self._config

    def list_servers(self):
        """List all configured server names and their status."""
        self._ensure_loaded()
        result = []
        for name in sorted(self._config.keys()):
            client = self._servers.get(name)
            raw = self._config.get(name) or {}
            cfg = normalize_server_cfg(raw)
            live = client is not None and client._connected
            result.append({
                "name": name,
                "connected": live,
                "status": "connected" if live else "disconnected",
                "transport": cfg.get("transport") or "stdio",
                "url": cfg.get("url") or "",
                "command": cfg.get("command") or "",
                "tool_count": len(client._tools_cache) if client and client._tools_cache else 0,
            })
        return result

    def get_all_tools(self):
        """Get all tools from all connected MCP servers, as tool schemas.

        Returns list of tool schema dicts compatible with the agent's tool list.
        """
        self._ensure_loaded()
        all_tools = []

        for name, cfg in self._config.items():
            client = self._get_or_start_server(name)
            if not client:
                continue
            try:
                tools = client.list_tools()
                for t in tools:
                    # Convert MCP tool schema to OpenAI function format
                    schema = {
                        "type": "function",
                        "function": {
                            "name": f"mcp__{name}__{t['name']}",
                            "description": t.get("description", f"MCP tool from {name}"),
                            "parameters": t.get("inputSchema", {
                                "type": "object",
                                "properties": {},
                            }),
                        },
                        "category": "mcp",
                        "_mcp_server": name,
                        "_mcp_tool": t["name"],
                    }
                    all_tools.append(schema)
            except Exception:
                continue

        return all_tools

    def _get_or_start_server(self, name):
        """Get an existing server client or start a new one."""
        if name in self._servers:
            existing = self._servers[name]
            # 子进程崩了 / 长连接断了之后自动重连，否则工具会一直静默失败
            if existing.is_alive():
                return existing
            try:
                existing.stop()
            except Exception:
                pass
            self._servers.pop(name, None)

        self._ensure_loaded()
        cfg = normalize_server_cfg(self._config.get(name))
        transport = cfg.get("transport") or "stdio"
        command = cfg.get("command", "")
        url = cfg.get("url", "")

        if transport == "stdio" and not command:
            return None
        if transport in ("http", "sse") and not url:
            return None
        if transport not in ("stdio", "http", "sse"):
            return None

        client = MCPServerClient(
            name,
            command=command,
            args=cfg.get("args", []) or [],
            env=cfg.get("env", {}) or {},
            cwd=self.project_dir,
            transport=transport,
            url=url,
            headers=cfg.get("headers") or {},
            proxy=cfg.get("proxy") or "",
            timeout=cfg.get("timeout"),
        )
        ok, _ = client.start()
        if not ok:
            return None

        self._servers[name] = client
        return client

    def call_tool(self, server_name, tool_name, arguments=None):
        """Call a tool on a specific MCP server."""
        client = self._get_or_start_server(server_name)
        if not client:
            return f"[MCP] 服务器 {server_name} 未连接或不存在"

        result = client.call_tool(tool_name, arguments)

        # Format result as text
        if isinstance(result, dict) and result.get("isError"):
            content = result.get("content", [])
            text = "\n".join(
                c.get("text", "") for c in content if c.get("type") == "text"
            )
            return f"[MCP Error] {text}"

        if isinstance(result, dict) and "content" in result:
            content = result["content"]
            text_parts = []
            for c in content:
                if c.get("type") == "text":
                    text_parts.append(c.get("text", ""))
            return "\n".join(text_parts) if text_parts else str(result)

        return str(result)

    def stop_all(self):
        """Stop all MCP server processes."""
        for client in self._servers.values():
            client.stop()
        self._servers.clear()


# Module-level cache: project_dir -> MCPManager
_MANAGERS = {}


def get_mcp_manager(project_dir):
    """Get or create the MCPManager for a project directory."""
    key = os.path.abspath(project_dir)
    if key not in _MANAGERS:
        _MANAGERS[key] = MCPManager(project_dir)
    return _MANAGERS[key]

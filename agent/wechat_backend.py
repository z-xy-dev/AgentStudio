"""微信后端抽象层（MessageBackend）。

为什么抽象：个人微信后端五花八门且随时可能失效
(gewechat 被下架、WeChatFerry 2025-05 停止维护归档、padlocal 付费…)，
把"消息进出"抽象成统一接口，切换后端只换一个实现类，
桥接层 / agent 逻辑完全不动。

已实现后端（★ = 默认 / 推荐）：
- ★ WeComBackend      : 企业微信官方「智能机器人」长连接（官方接口、零封号、
                        免费、无需公网 IP）—— 默认后端，见 WECHAT_SETUP.md
- WxAutoBackend      : wxauto（Windows UI 自动化，操作本机已登录微信；仅微信 3.9.x）
- MockBackend        : 测试 / 本地调试，不连任何真实微信
- GeweChatBackend    : gewechat（iPad 协议，Docker 本地 REST API；违规有封号风险）
- WeChatFerryBackend : WeChatFerry（Windows + 微信 3.9.x，本地 Hook；已停维护）

后续要接 padlocal / wechatpadpro，只需再写一个 MessageBackend 子类。
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import threading
import time


@dataclass
class IncomingMessage:
    from_user: str
    text: str
    msg_id: str = ""
    is_group: bool = False
    group_id: str = ""
    raw: dict = field(default_factory=dict)


class MessageBackend(ABC):
    name = "base"

    def __init__(self):
        self._cb = None
        self._running = False

    def on_message(self, callback):
        self._cb = callback

    def _dispatch(self, msg: IncomingMessage):
        if self._cb:
            self._cb(msg)

    @abstractmethod
    def start(self):
        ...

    @abstractmethod
    def stop(self):
        ...

    @abstractmethod
    def send_text(self, to_user, text):
        ...

    @abstractmethod
    def is_logged_in(self):
        ...

    def get_login_qr(self):
        """返回登录二维码内容(字符串/URL)，子类按需实现。"""
        return None


class MockBackend(MessageBackend):
    """用于测试与本地调试，不连任何真实微信。"""
    name = "mock"

    def __init__(self):
        super().__init__()
        self.sent = []          # [(to_user, text), ...]
        self.qr = "MOCK_QR"

    def start(self):
        self._running = True

    def stop(self):
        self._running = False

    def send_text(self, to_user, text):
        self.sent.append((to_user, text))

    def is_logged_in(self):
        return True

    def get_login_qr(self):
        return self.qr

    # --- 测试辅助 ---
    def inject(self, from_user, text, msg_id=None, is_group=False, group_id=""):
        mid = msg_id or f"{from_user}-{time.time()}"
        self._dispatch(IncomingMessage(
            from_user=from_user, text=text, msg_id=mid,
            is_group=is_group, group_id=group_id,
        ))


class GeweChatBackend(MessageBackend):
    """gewechat（iPad 协议，Docker 本地 REST API）。

    容器端口 2531=API，2532=文件下载。Token 通过 X-GEWE-TOKEN 头传递。
    首次上线流程：tools/getTokenId(取 token) → login/getLoginQrCode(取二维码+appId)
    → 手机扫码并在微信里点"登录" → 之后 login/checkOnline / message/pull /
    message/postText 都复用同一个 appId（设备号）。

    ⚠️ 原版 gewechat 已被下架，请使用仍在维护的社区 fork，例如
       registry.cn-chengdu.aliyuncs.com/tu1h/wechotd:alpine
    下面接口路径以常见 fork 为准，接入时按你实际镜像的 API 校正。
    """
    name = "gewechat"

    def __init__(self, base_url="http://127.0.0.1:2531", token="", app_id=0, poll_interval=2.0):
        super().__init__()
        self.base_url = base_url.rstrip("/")
        self.token = token or ""
        self.app_id = app_id or ""   # appId 是字符串设备号，空=未登录
        self.uuid = ""
        self.poll_interval = poll_interval
        self._thread = None

    # --- 低层请求 ---
    def _req(self, method, path, need_token=True, **kw):
        import requests
        headers = {}
        if need_token and self.token:
            headers["X-GEWE-TOKEN"] = self.token
        url = f"{self.base_url}/v2/api/{path}"
        resp = requests.request(method, url, headers=headers, timeout=20, **kw)
        return resp.json()

    def _fetch_token(self):
        """取接口 token（无需鉴权）；失败抛异常由调用方转成清晰报错。"""
        r = self._req("POST", "tools/getTokenId", need_token=False)
        data = r.get("data")
        tok = ""
        if isinstance(data, dict):
            tok = data.get("token") or ""
        elif isinstance(data, str):
            tok = data
        if not tok:
            raise RuntimeError(f"获取 token 失败：{r}")
        self.token = tok
        return tok

    def start(self):
        if self._running:
            return
        # token 每次容器启动都会重新生成，这里现取；容器未运行则抛异常
        self._fetch_token()
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def is_logged_in(self):
        if not self.app_id:
            return False
        try:
            r = self._req("POST", "login/checkOnline", json={"appId": self.app_id})
            d = r.get("data") or {}
            return bool(d.get("online") if isinstance(d, dict) else d)
        except Exception:
            return False

    def get_login_qr(self):
        """返回二维码 PNG 的 base64 字符串（前端用 data:image/png;base64 渲染）。"""
        try:
            if not self.token:
                self._fetch_token()
            payload = {"appId": self.app_id} if self.app_id else {}
            r = self._req("POST", "login/getLoginQrCode", json=payload)
            d = r.get("data", {}) or {}
            # 首次取码会下发 appId（设备号），后续 pull/postText 必须复用同一个
            if d.get("appId"):
                self.app_id = d["appId"]
            if d.get("uuid"):
                self.uuid = d["uuid"]
            return d.get("qrImgBase64") or d.get("qrData") or d.get("url")
        except Exception:
            return None

    def send_text(self, to_user, text):
        if not self.app_id:
            return  # 未登录无法发送，静默降级避免击穿工作线程
        self._req("POST", "message/postText",
                  json={"appId": self.app_id, "toWxid": to_user, "content": text})

    def creds(self):
        """暴露当前 token/app_id，供 server 持久化到 config.json。"""
        return {"token": self.token, "app_id": self.app_id}

    def _poll_loop(self):
        while self._running:
            try:
                if self.app_id:
                    r = self._req("POST", "message/pull", json={"appId": self.app_id})
                    data = r.get("data") or {}
                    # 兼容两种返回结构：data 直接是列表，或 data.list 是列表
                    items = data if isinstance(data, list) else (data.get("list") or [])
                    for m in items:
                        if m.get("type") == 1:  # 文本
                            self._dispatch(IncomingMessage(
                                from_user=m.get("fromUser", ""),
                                text=m.get("content", ""),
                                msg_id=str(m.get("msgId", m.get("id", "")) or ""),
                                is_group=bool(m.get("isGroup", False)),
                                group_id=m.get("fromGroup", ""),
                                raw=m,
                            ))
            except Exception:
                pass
            time.sleep(self.poll_interval)


class WxAutoBackend(MessageBackend):
    """wxauto（直接驱动本机 Windows 微信客户端，UIAutomation）。

    为什么用它：不登录任何额外微信号、不走 iPad/pad 协议，也就没有"协议封号"
    风险——它只是像人一样操作你电脑上**已经登录**的那个微信窗口来读写消息。
    这是"手机控制 PC"最稳妥的通道：手机微信给"文件传输助手"（或你配置的监听
    对象）发指令，电脑端微信收到后交给 agent 执行，结果原路发回。

    前提：仅 Windows；电脑上微信客户端保持登录并运行（最小化也行）。
    依赖：pip 安装 wxauto（本实现延迟导入，未安装不影响其它后端）。
    ⚠️ 轮询读取消息很轻，不会抢焦点；但发送回复需要短暂操作微信窗口。
    """
    name = "wxauto"

    def __init__(self, listen_to=None, poll_interval=2.0):
        super().__init__()
        self.listen_to = [w for w in (listen_to or ["文件传输助手"]) if w]
        self.poll_interval = poll_interval
        self._wx = None
        self._thread = None
        self._last_err = ""

    def _ensure(self):
        if self._wx is None:
            from wxauto import WeChat  # 延迟导入：未安装时仅本后端不可用
            self._wx = WeChat()
        return self._wx

    def start(self):
        if self._running:
            return
        wx = self._ensure()  # 微信未登录/未运行会抛异常，由路由层转成清晰报错
        for who in self.listen_to:
            try:
                wx.AddListenChat(who)
            except Exception as e:  # noqa: BLE001
                self._last_err = f"监听 {who} 失败：{e}"
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def is_logged_in(self):
        # 注意：不能在这里 _ensure()，否则每次状态轮询都会新建 WeChat() 抢焦点
        if self._wx is None:
            return False
        try:
            return bool(self._wx.nickname)
        except Exception:
            return False

    def get_login_qr(self):
        return None  # 用本机已登录的微信客户端，无需扫码

    def current_user(self):
        if self._wx is None:
            return ""
        try:
            return self._wx.nickname or ""
        except Exception:
            return ""

    def send_text(self, to_user, text):
        try:
            self._ensure().SendMsg(text, to_user)
        except Exception as e:  # noqa: BLE001
            self._last_err = str(e)

    def _poll_loop(self):
        while self._running:
            try:
                wx = self._wx
                if wx is not None:
                    for who in list(self.listen_to):
                        try:
                            msgs = wx.GetListenMessage(who) or []
                        except Exception as e:  # noqa: BLE001
                            self._last_err = str(e)
                            continue
                        for m in msgs:
                            t = getattr(m, "type", "")
                            if t in ("sys", "time", "recall"):
                                continue
                            content = (getattr(m, "content", "") or "").strip()
                            if not content:
                                continue
                            self._dispatch(IncomingMessage(
                                from_user=who,                      # 以会话名作身份/回复目标
                                text=content,
                                msg_id=str(getattr(m, "id", "") or ""),
                                is_group=False,
                                group_id="",
                                raw={},
                            ))
            except Exception as e:  # noqa: BLE001
                self._last_err = str(e)
            time.sleep(self.poll_interval)


class _QuietLogger:
    """给官方 SDK 用的静默日志器，避免其刷屏。"""

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        pass

    def warn(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass


class WeComBackend(MessageBackend):
    """企业微信「智能机器人」长连接后端（官方接口，零封号风险）。

    走官方 AI 机器人 WebSocket 长连接（wss://openws.work.weixin.qq.com）：
    你在（手机/电脑）企业微信里给机器人发消息 → 长连接推送给我们 → 交给 agent
    执行 → 用主动推送(aibot_send_msg)把结果发回同一会话。

    依赖官方 SDK：pip install wecom-aibot-python-sdk（模块名 aibot）。
    ⚠️ 需先在企业微信管理后台创建「智能机器人」→ 开启 API 模式=长连接，拿到 BotID/Secret。
    """
    name = "wecom"

    def __init__(self, bot_id="", secret=""):
        super().__init__()
        self.bot_id = bot_id or ""
        self.secret = secret or ""
        self._client = None
        self._loop = None
        self._thread = None
        self._auth_event = threading.Event()
        self._authenticated = False
        self._last_err = ""
        self._routes = {}   # userid -> (chatid, chat_type)

    # --- 凭证 ---
    def set_credentials(self, bot_id, secret):
        changed = (bot_id != self.bot_id) or (secret != self.secret)
        self.bot_id = bot_id or ""
        self.secret = secret or ""
        if changed and self._running:
            try:
                self.stop()
            except Exception:
                pass
            time.sleep(0.3)
            try:
                self.start()
            except Exception as e:  # noqa: BLE001
                self._last_err = str(e)

    # --- 连接管理 ---
    def start(self):
        if self._running:
            return
        if not self.bot_id or not self.secret:
            raise RuntimeError("缺少 BotID / Secret（请在设置页填写企业微信机器人凭证）")
        self._auth_event.clear()
        self._authenticated = False
        self._last_err = ""
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        # 等认证结果，给路由层明确的成功/失败信号
        if not self._auth_event.wait(timeout=12):
            self._running = False
            raise RuntimeError(self._last_err or "连接超时（检查 BotID/Secret 是否正确、网络是否可访问企业微信）")
        if not self._authenticated:
            self._running = False
            raise RuntimeError(self._last_err or "认证失败（BotID/Secret 可能不正确）")

    def _run_loop(self):
        import asyncio
        from aibot import WSClient, WSClientOptions  # 延迟导入
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        opts = WSClientOptions(bot_id=self.bot_id, secret=self.secret, logger=_QuietLogger())
        client = WSClient(opts)
        self._client = client
        client.on("authenticated", self._on_authenticated)
        client.on("error", self._on_error)
        client.on("disconnected", self._on_disconnected)
        client.on("message.text", self._on_text)
        try:
            loop.run_until_complete(client.connect())
            loop.run_forever()
        except Exception as e:  # noqa: BLE001
            self._last_err = str(e)
            self._running = False
            self._auth_event.set()
        finally:
            try:
                loop.close()
            except Exception:
                pass

    def _on_authenticated(self):
        self._authenticated = True
        self._last_err = ""
        self._auth_event.set()

    def _on_error(self, err):
        self._last_err = str(err)
        self._auth_event.set()

    def _on_disconnected(self, reason):
        self._authenticated = False
        if not self._auth_event.is_set():
            self._last_err = f"连接断开：{reason}"
            self._auth_event.set()

    def stop(self):
        self._running = False
        self._authenticated = False
        try:
            if self._client is not None:
                self._client.disconnect()
        except Exception:
            pass
        try:
            if self._loop is not None and self._loop.is_running():
                self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        self._client = None

    # --- 消息 ---
    def _on_text(self, frame):
        body = frame.get("body") or {}
        uid = ((body.get("from") or {}).get("userid")) or ""
        chatid = body.get("chatid") or ""
        chattype = body.get("chattype") or "single"
        content = ((body.get("text") or {}).get("content")) or ""
        msgid = body.get("msgid") or ""
        if not uid or not content.strip():
            return
        target = chatid if chattype == "group" else uid
        self._routes[uid] = (target, 2 if chattype == "group" else 1)
        self._dispatch(IncomingMessage(
            from_user=uid, text=content.strip(), msg_id=str(msgid),
            is_group=(chattype == "group"), group_id=chatid, raw=body,
        ))

    def is_logged_in(self):
        try:
            return bool(self._client) and bool(self._client.is_connected) and self._authenticated
        except Exception:
            return False

    def get_login_qr(self):
        return None  # 无需扫码：后台直接配 BotID/Secret

    def send_text(self, to_user, text):
        target, chat_type = self._routes.get(to_user, (to_user, 1))
        body = {"msgtype": "markdown", "markdown": {"content": text}, "chat_type": chat_type}
        try:
            if self._client and self._loop:
                import asyncio
                fut = asyncio.run_coroutine_threadsafe(
                    self._client.send_message(target, body), self._loop)
                fut.result(timeout=15)
        except Exception as e:  # noqa: BLE001
            self._last_err = str(e)


class WeChatFerryBackend(MessageBackend):
    """WeChatFerry（Windows + 微信 3.9.x，本地 Hook）。

    wcferry 库需单独 pip install，且需本机运行指定版本微信客户端
    （3.9.5.81 / 3.9.12.17，关闭自动更新）。
    延迟导入：未安装 wcferry 时不影响其它模块导入。
    ⚠️ 该项目已于 2025-05 停止维护并归档，介意可改用 gewechat fork 或付费 iPad 网关。
    """
    name = "wechatferry"

    def __init__(self):
        super().__init__()
        self._wcf = None

    def _ensure(self):
        if self._wcf is None:
            from wcferry import Wcf
            self._wcf = Wcf()
        return self._wcf

    def start(self):
        wcf = self._ensure()
        if not wcf.start():
            raise RuntimeError("WeChatFerry 启动失败：请确认已登录微信 3.9.x 客户端")
        wcf.register_msg_callback(self._on_msg)
        self._running = True

    def _on_msg(self, msg):
        if getattr(msg, "is_self", False):
            return
        if msg.type == 1:  # 文本
            self._dispatch(IncomingMessage(
                from_user=msg.sender,
                text=msg.content,
                msg_id=str(msg.id),
                is_group=getattr(msg, "is_group", False),
                group_id=getattr(msg, "roomid", "") or "",
                raw={},
            ))

    def stop(self):
        if self._wcf:
            try:
                self._wcf.stop()
            except Exception:
                pass
        self._running = False

    def send_text(self, to_user, text):
        self._ensure().send_text(text, to_user)

    def is_logged_in(self):
        try:
            return bool(self._ensure().get_self_info())
        except Exception:
            return False

    def get_login_qr(self):
        return None  # WeChatFerry 用已登录的桌面客户端，无需扫码

"""微信会话 / 安全 / 限流管理（与具体后端无关）。

职责：
- 把微信用户稳定映射到一个 AgentStudio 会话(conv_id)，实现多轮上下文
- 白名单：谁能用这个 bot（"谁都能加" ≠ "谁都能指挥"，必须锁死本人）
- 限流、去重、长消息切分
"""
import json
import os
import threading
import time


class WeChatSessionManager:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.map_path = os.path.join(data_dir, "wechat_sessions.json")
        self._lock = threading.Lock()
        self._map = self._load()
        # 运行时计数（不落盘）
        self._rate = {}          # user_key -> [timestamps]
        self._seen = {}          # msg_id -> expire_ts
        self._rate_lock = threading.Lock()

    def _load(self):
        try:
            with open(self.map_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save(self):
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(self.map_path, "w", encoding="utf-8") as f:
                json.dump(self._map, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    @staticmethod
    def user_key(backend_name, from_user):
        # 不同后端同一微信用户的标识可能不同，按 backend+from 区分
        return f"{backend_name}:{from_user}"

    def get_conv(self, key):
        with self._lock:
            return self._map.get(key)

    def set_conv(self, key, conv_id):
        with self._lock:
            self._map[key] = conv_id
        self._save()

    # ---- 安全 ----
    def is_allowed(self, key, allowlist):
        """allowlist 为空表示完全关闭；否则只放行列表内的 user_key。"""
        if not allowlist:
            return False
        for a in allowlist:
            if key == a or key.endswith(":" + a):
                return True
        return False

    def rate_ok(self, key, max_per_min=10):
        now = time.time()
        with self._rate_lock:
            ts = self._rate.get(key, [])
            ts = [t for t in ts if now - t < 60]
            if len(ts) >= max_per_min:
                self._rate[key] = ts
                return False
            ts.append(now)
            self._rate[key] = ts
            return True

    def dedup(self, msg_id, ttl=300):
        now = time.time()
        with self._rate_lock:
            self._seen = {k: v for k, v in self._seen.items() if v > now}
            if msg_id in self._seen:
                return False
            self._seen[msg_id] = now + ttl
            return True

    @staticmethod
    def split_long(text, limit=1800):
        if not text:
            return [""]
        if len(text) <= limit:
            return [text]
        chunks = []
        cur = ""
        for ch in text:
            cur += ch
            if len(cur) >= limit:
                chunks.append(cur)
                cur = ""
        if cur:
            chunks.append(cur)
        return chunks

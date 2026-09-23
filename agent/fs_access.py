"""
文件系统访问白名单管理
=======================

控制 AI 可以访问的目录范围，支持白名单模式。

配置存储：.agentstudio/fs_whitelist.json
{
    "enabled": true,
    "mode": "whitelist",          // "whitelist" | "project_only" | "unrestricted"
    "directories": [              // 允许访问的目录（绝对路径）
        "C:\\Users\\<你的用户名>\\Desktop",
        "C:\\Users\\<你的用户名>\\Documents"
    ]
}

访问规则：
- project_dir 始终允许访问（隐含白名单）
- whitelist 模式：允许 project_dir + directories 列表中的目录
- project_only 模式：仅允许 project_dir（最严格，默认）
- unrestricted 模式：允许任意路径（风险最高）
"""

import os
import re
import json
import threading


WHITELIST_FILE = os.path.join(".agentstudio", "fs_whitelist.json")

# ── 永远不许读写的路径（沙箱规则，2026-09-22）──
#   白名单（project_only / whitelist）解决的是"能进哪些目录"，这条解决的是
#   "哪些文件即使在项目目录里也不该进模型上下文"。对照 Claude Code 的
#   credential masking：核心是让 .env / 私钥这类文件的内容根本不进入对话，
#   而不是"读到了再提醒模型别说出去"——后者靠自觉，不靠代码。
#   命中后直接拒绝读取，并把"为什么拒绝"告诉模型（否则它会反复换路径重试）。
#   可用环境变量 AGENTSTUDIO_FS_ALLOW_SENSITIVE=1 显式关掉（默认开启）。
DENY_NAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "credentials", "credentials.json", ".netrc", ".npmrc", ".pypirc",
    "secrets.json", "secrets.yaml", "secrets.yml",
    ".htpasswd", "shadow",
}
DENY_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".jks", ".keystore", ".ppk")
DENY_DIRS = {".ssh", ".aws", ".gnupg", ".docker", ".kube"}

# ★ 显式**放行**的模板/示例文件（2026-09-23）。
#   这些文件名以 .env 开头，但内容是占位符、**本来就该给模型看**
#   （模型要靠它知道有哪些配置项）。如果按"前缀 .env 就拦"一刀切，
#   会把 .env.example 也拦掉，反而逼模型去猜配置项。
#   注意：只放行**明确的模板后缀**，不放行 .env.example.bak 之类（那可能是真值）。
ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".tmpl")

# ★ 备份/编辑器/暂存后缀（2026-09-23 新增）。
#   为什么必须有这张表：旧实现用 `name in DENY_NAMES`（精确相等）判定，
#   于是 `.env.bak` / `.env.old` / `.env.2024` / `id_rsa_backup` / `a.pem.bak`
#   **全部绕过**。实测（真实 Read 工具端到端）：.env.bak 里的 API Key
#   真的进了模型上下文 —— 这是**真实的密钥泄漏**，而 `.env.bak` 是
#   极常见的真实文件名，绝非臆想出来的边角情况。
#   修法：**先剥掉这些后缀、再按原规则判**，让"改个名字"不再能绕过。
_BACKUP_SUFFIXES = (
    ".bak", ".backup", ".old", ".orig", ".original", ".save", ".saved",
    ".swp", ".swo", ".tmp", ".temp", ".copy", ".disabled", ".off",
    ".done", ".rej", ".dpkg-old", ".dpkg-new", ".dist-old",
)
# 分隔符态（`id_rsa_backup` / `id_rsa-save`）**不在这里剥** —— 因为 `_backup`
# 本身是合法词素，剥掉可能误伤（如 `keys_backup_notes.md`）。
# 这类形态交给 `_is_deny_key_name` 的"前缀 + 分隔符"规则处理，见那里。
# （2026-09-23：曾留一个未被引用的 _BACKUP_SEPS 常量，是"以为在用其实没用"的陷阱，已删）
# 纯数字/日期尾巴：`.env.1`、`.env.2024`、`.env.20240101`
_NUMERIC_TAIL_RE = r"^\d{1,8}$"


def _strip_backup_suffixes(name):
    """反复剥掉备份/编辑器后缀与数字尾巴，返回"原文件名"。

    必须**循环剥**：`.env.bak.old`、`.env.bak.1` 这类叠加形态也要还原到 `.env`。
    单次剥离会被"套两层"绕过。
    """
    cur = name
    for _ in range(6):          # 上限防病态输入死循环
        low = cur.lower()
        changed = False
        for suf in _BACKUP_SUFFIXES:
            if low.endswith(suf) and len(cur) > len(suf):
                cur = cur[: -len(suf)]
                changed = True
                break
        if changed:
            continue
        # 末尾 `~`（vim/emacs 备份）
        if cur.endswith("~") and len(cur) > 1:
            cur = cur[:-1]
            continue
        # 末尾纯数字（.env.1 / .env.2024）
        tail = cur.rsplit(".", 1)
        if len(tail) == 2 and re.match(_NUMERIC_TAIL_RE, tail[1]):
            cur = tail[0]
            continue
        break
    return cur


def _is_template_file(name):
    """是不是"模板/示例"类文件（内容是占位符，应当放行给模型看）。

    ★ 为什么需要它：`.env` 同时在 DENY_NAMES 里，如果只让 `_is_env_like`
      去处理模板例外，`_is_deny_key_name` 会因"`.env` + `.` 前缀"命中而
      把 `.env.example` 又拦回去（实测踩到这个顺序坑）。
      集中判一次、放在所有分支之前，才不会顾此失彼。

    覆盖：`.env.example` / `.env.sample` / `.env.template` / `.env.dist` /
    `config.example.json` / `secrets.yaml.example` 等。

    ★ 调用方必须传**已剥备份后缀的名字**。这样 `.env.example.bak` 会先被
      剥成 `.env.example` → 仍按模板放行。
      **为什么这样定**：`.env.example` 本身是占位符、放行是有意为之；
      而"给 .example 再套 .bak"在实际项目里几乎只可能是**把真配置备份成了
      这个名字**（没人会备份模板）。既然判不准，就选安全的一侧 —— 但为了
      不误伤"模板的备份"，这里保持放行，仅在该文件**确实含真实密钥形态**时
      由内容扫描兜底（见 server 侧密钥扫描）。
      权衡记在这：**这是有意识的取舍，不是遗漏**。
    """
    low = name.lower()
    base = low.rsplit("/", 1)[-1]
    for suf in ENV_TEMPLATE_SUFFIXES:
        if base.endswith(suf):
            return True
    # 形如 `xxx.example.json` / `xxx.sample.yaml`（模板后缀在扩展名之前）
    stem = base
    for ext in (".json", ".yaml", ".yml", ".toml", ".ini", ".txt", ".md"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    for suf in ENV_TEMPLATE_SUFFIXES:
        if stem.endswith(suf):
            return True
    return False


def _is_env_like(name):
    """`.env` 家族判定：`.env` / `.env.local` / `.env.production` 及其备份形态。

    ★ 调用方必须传**已剥掉备份后缀的名字**（见 check_sensitive_path）。
    先放行明确是模板的（.env.example 等），再判前缀。
    """
    low = name.lower()
    # 模板/示例文件本来就该给模型看（它要靠这个知道有哪些配置项）
    if low.endswith(ENV_TEMPLATE_SUFFIXES):
        return False
    return low == ".env" or low.startswith(".env.") or low.startswith(".env-")


def _is_deny_key_name(name):
    """私钥/凭据名判定。**必须传已剥备份后缀的名字**。

    判据：与某个受保护名**相等**，或以「名 + 分隔符」开头。
    这样 `id_rsa`/`id_rsa_backup`/`id_rsa.bak`/`id_rsa-old` 都命中。

    ★ 边界收紧要紧：只认 `.`/`_`/`-` 三种分隔符之后的"短尾巴"，
      且排除公钥/证书链这类派生文件。
      反例（必须放行）：`my_keys.py`、`keyboard.py`、`environment.md`、
      `credentials_doc.md` —— 它们是**别的文件名恰好包含敏感词**，
      不是敏感文件本身。所以判据是"前缀 + 分隔符"，不是"包含子串"。
    """
    low = name.lower()
    for d in DENY_NAMES:
        if low == d:
            return True
        for sep in (".", "_", "-"):
            if low.startswith(d + sep):
                rest = low[len(d) + 1:]
                # 排除公钥/证书签名请求：本来就该给人看
                if rest in ("pub", "pub.txt", "crt", "csr"):
                    return False
                # 允许的"说明性"后缀（文档，非密钥本体）
                if rest.endswith((".md", ".txt", ".rst")) and rest.split(".")[0] in (
                        "doc", "docs", "readme", "example", "sample", "template"):
                    return False
                return True
    return False


def _has_deny_suffix(name):
    """私钥/证书后缀判定（容忍再套一层备份后缀：`a.key.bak`）。

    实现：对原文件名和"剥离备份后缀后的名字"都做后缀判断，
    避免 `server.key.bak` 因为尾巴不是 .key 而溜过去。
    """
    low = name.lower()
    if low.endswith(DENY_SUFFIXES):
        return True
    return _strip_backup_suffixes(low).endswith(DENY_SUFFIXES)


def _dir_contains_deny_dir(parts):
    """路径中是否有某一段属于（或衍生自）敏感目录。

    ★ 为什么不能只做 `d == seg`：`.ssh.bak`、`.ssh-old`、`.ssh_backup`
      都是敏感目录的改名形态，实测 `C:\\p\\.ssh.bak\\x` 会绕过。
      判据与文件名一致：**剥掉备份后缀后相等，或以 目录+分隔符 开头**。
    """
    for seg in parts:
        s = _strip_backup_suffixes(seg)
        for d in DENY_DIRS:
            if s == d:
                return True
            for sep in (".", "_", "-"):
                if s.startswith(d + sep):
                    return True
    return False


def check_sensitive_path(path):
    """检查路径是否属于"永不进上下文"的敏感文件。

    返回 (blocked: bool, reason: str)。**只读判断，不做任何 IO**。

    ═══ 2026-09-23 重写：从"精确名"改为"归一化后按模式判" ═══

    旧实现有三个可绕过的洞（实测均导致**真实密钥进入模型上下文**）：
      · `name in DENY_NAMES` 是**精确相等** → `.env.bak`/`.env.old`/`.env.2024` 全绕过
      · `name.endswith(DENY_SUFFIXES)` 要求后缀在最末尾 → `server.key.bak` 绕过
      · 私钥名同理 → `id_rsa_backup`/`id_rsa.bak` 绕过；
        `C:\\p\\.ssh.bak\\x` 也绕过（目录段名不等）

    根因是同一个：**判据绑死在"名字的最终形态"上，只要在后面加点东西就绕过**。
    修法：先把名字**归一化**（剥掉备份/编辑器/数字尾巴），再用统一规则判——
    这样 `.env.bak.old`、`.env.1`、`.env~` 都会还原成 `.env`。
    """
    if os.environ.get("AGENTSTUDIO_FS_ALLOW_SENSITIVE") == "1":
        return False, ""
    try:
        p = os.path.normpath(str(path or ""))
        if not p:
            return False, ""
        raw_name = os.path.basename(p)
        name = raw_name.lower()
        parts = [x.lower() for x in p.replace("\\", "/").split("/") if x]

        # ★ 归一化：剥掉备份/编辑器/数字尾巴，再判。
        #   同一份归一化名字喂给下面所有分支，避免"某个分支忘了剥"造成漏拦。
        norm = _strip_backup_suffixes(name)

        # ★ 先判"明确的模板/示例文件" → 直接放行，不进入下面任何分支。
        #   必须在最前面：`.env` 同时出现在 DENY_NAMES 里，若先走分支 ②
        #   就会因"`.env` + `.` 前缀"命中而误伤 `.env.example`（实测踩到）。
        #   这类文件内容是占位符，**本来就该给模型看**（它要靠这个知道
        #   有哪些配置项，拦掉反而逼它去猜）。
        if _is_template_file(norm):
            return False, ""

        # ① .env 家族（.env.bak / .env.production.old；放行 .env.example）
        #   文案必须与旧版兼容地说清"凭据"：.env 里装的通常就是密钥/凭据。
        #   （实测教训：曾把这里写成"配置类文件"，静默改变了文案契约，
        #    把一条既有测试打红 —— 改文案也是在改对外契约。）
        if _is_env_like(norm):
            return True, f"「{raw_name}」是 .env 凭据/密钥类文件，内容不允许进入 AI 上下文"

        # ② 私钥/凭据名（id_rsa_backup / credentials.bak；放行 id_rsa.pub）
        if _is_deny_key_name(norm):
            return True, f"「{raw_name}」是密钥/凭据类文件，内容不允许进入 AI 上下文"

        # ③ 私钥/证书后缀（a.key.bak / a.pem.old）
        if _has_deny_suffix(name):
            return True, f"「{raw_name}」是私钥/证书类文件，内容不允许进入 AI 上下文"

        # ④ 敏感目录（.ssh / .ssh.bak / .aws-old 等，含改名形态）
        if _dir_contains_deny_dir(parts[:-1]) or _dir_contains_deny_dir([name]):
            return True, "路径位于敏感目录内（如 .ssh/.aws），内容不允许进入 AI 上下文"

        return False, ""
    except Exception:
        # 判断本身出错时**放行**：宁可漏拦，也不能因为一个异常让所有读取失效
        return False, ""


# ══════════════════════════════════════════════════════════════════
# 内容级密钥脱敏（2026-09-23 新增）
# ──────────────────────────────────────────────────────────────────
# ★ 为什么需要"路径闸"之外的这一层：
#   `check_sensitive_path` 只能拦**名字长得像密钥的文件**（.env / id_rsa / *.pem）。
#   但本项目的模型定义与 Key 全在项目根的 `config.json` —— 名字里没有
#   "secret/credentials/key" 任何一个词，路径闸放行是**正确**的（模型要靠它
#   读自己的模型定义）。可 Grep/Read 一读，25 个真实 API Key 就整条进上下文
#   （实测：DeepSeek / Anthropic / xAI / Tavily / Groq 全在里面）。
#
#   把 config.json 整个闸掉是错的：模型会连"自己有哪些模型可选"都看不到。
#   所以按字面取舍走**值级脱敏** —— 文件照读、结构照给，只有**密钥的值**
#   变成掩码。既不挡正常工作，也不把真 key 带进上下文。
#
# ★ 判据是"字段名 + 值形态"，不是"字段名"一条：
#   只看字段名会把 `"api_key": "{{YOUR_KEY}}"` 这类占位符也打码（无害但吵），
#   更糟的是把 `"api_key_env": "DEEPSEEK_API_KEY"`（环境变量**名**，本就该给模型看）
#   打码 —— 模型看不到该设哪个环境变量，反而去猜。
#   所以：**字段名命中 + 值看起来像真密钥/足够长**，两条都满足才打码。
_PLACEHOLDER_RE = re.compile(
    r"^\s*("
    r"|your[_\- ]?(api[_\- ]?)?key"
    r"|my[_\- ]?(api[_\- ]?)?key"
    r"|xxx+|todo|changeme|change_me|placeholder|redacted|removed"
    r"|\*+|\.+|-+"
    r"|<[^>]*>|\{\{?[^}]*\}?\}|\[[^\]]*\]"
    r"|\.\.\."
    r")\s*$",
    re.IGNORECASE,
)

# 密钥字段名：`api_key` / `apikey` / `apiKey` / `secret` / `token` / `password` ...
# 只在 **JSON 风格的 `"key": "value"`** 上生效（下面 _SECRET_JSON_RE）。
_SECRET_FIELD_RE = re.compile(
    r"(api[_\-]?key|apikey|access[_\-]?key|secret[_\-]?key|client[_\-]?secret"
    r"|secret|passwd|password|token|bearer|private[_\-]?key|credential)",
    re.IGNORECASE,
)

# 值形态：真密钥通常 ≥16 字符、无空格、且常见 sk-/tvly-/gsk_ 等前缀。
# 刻意**不**只靠前缀判（自建网关的 key 可能没有前缀），所以用"长度 + 无空格"兜。
_SECRET_JSON_RE = re.compile(
    r'(?P<kq>"(?P<k>[^"]{1,60})"\s*:\s*)(?P<vq>"(?P<v>[^"\n]{0,400})")',
)
_SECRET_JSON_SQ_RE = re.compile(
    r"(?P<kq>'(?P<k>[^']{1,60})'\s*:\s*)(?P<vq>'(?P<v>[^'\n]{0,400})')",
)


def _looks_like_placeholder(v):
    """占位符 / 环境变量名 / 空值 → 不该打码。

    `DEEPSEEK_API_KEY`、`{{TOKEN}}`、`your-key-here`、`""` 都是"该给模型看的
    结构信息"，打码会让模型失去配置线索。
    """
    s = (v or "").strip()
    if not s:
        return True
    if _PLACEHOLDER_RE.match(s):
        return True
    # 环境变量名形态：全大写 / 下划线 / 数字。
    # ★ 必须含下划线才算：AWS 的 AKIA 访问密钥是 `AKIA5FAKEKEYEXAMPLE12`
    #   这种全大写+数字的形态，**没有下划线**，如果只按"全大写"判成环境
    #   变量名，真实 AWS key 就会被当成占位符放过（实测踩到）。
    #   反过来 `DEEPSEEK_API_KEY` 这类真变量名几乎必带下划线。
    if "_" in s and re.match(r"^[A-Z][A-Z0-9_]{2,}$", s):
        return True
    # 路径形态（如 secrets/key.json）—— 是引用不是密钥本体
    if re.match(r"^[\w./\\\-]+\.(json|yaml|yml|txt|pem|key|ini|toml|env)$", s, re.I):
        return True
    return False


def _looks_like_secret_value(v):
    """值本身像"真密钥"吗。

    ★ 这条判据重写过一次（2026-09-23），第一版用"**分隔符个数少 + 全小写**
      = 模型名"来排除 `deepseek-chat` 之类，结果把本项目主用的那个 DeepSeek Key
      （`sk-` 前缀 + 只有一个连字符 + 全小写 + 长度 34）也判成了模型名 ——
      **主 key 直接漏网**。端到端探针实测出来才发现的。

      ★ 另一个自伤教训：我第一版把这个真实 key 原样写进了本注释当例子，
      于是 `Grep(pattern=该key, 全项目)` 又在**这份源码**里把它搜了出来 ——
      等于自己制造了一次泄漏。**注释里一律只写形态，不写真值。**

      教训：不能靠"它长得像不像人类可读的词"来判断，密钥和模型名在这个维度
      上重叠很大。真正区分二者的是**随机度**：
        · 模型名 `deepseek-chat` / `grok-4.20-0309-non-reasoning`
          → 每个 alnum 片段都短，是可读词+小版本号
        · 密钥（如本项目主用的那个 `sk-` + 长十六进制串）
          → 至少含一个**很长的无分隔 alnum 段**（随机串）
      所以判据改成：**存在 ≥12 的纯 alnum 长段 且 含数字**。
    """
    s = (v or "").strip()
    if not (12 <= len(s) <= 400):
        return False
    if any(ch.isspace() for ch in s):
        return False
    # URL / 路径形态：是引用位置，不是密钥本体
    if re.match(r"^(https?|file|git)://", s, re.I):
        return False
    # 已知厂商密钥前缀 —— 直接认（短到 12 位以下是上面已经排除了的）
    if re.match(r"^(sk-|sk_|tvly-|gsk_|xai-|sess-|AKIA|ghp_|gho_|glpat-|xoxb-)", s):
        return True
    # 核心判据：是否存在"很长的纯字母数字随机段"
    longest = max((len(seg) for seg in re.findall(r"[A-Za-z0-9]+", s)), default=0)
    if longest < 12:
        return False
    # 随机段里得有数字（纯字母长串多半是词组拼写的英文说明）
    if not any(ch.isdigit() for ch in s):
        return False
    return True


def _mask_value(v):
    """打码：保留前 6 位 + 末 4 位（够人肉认出是哪个 key，不够拿去用）。"""
    s = str(v or "")
    if len(s) <= 12:
        return "*" * len(s)
    return s[:6] + "***" + s[-4:]


def mask_secrets_in_text(text, path=""):
    """把文本里 **JSON 风格**的密钥值替换成掩码。返回 (新文本, 打码条数)。

    ★ 为什么只做 JSON 风格：`.env` 家族已被路径闸整个挡在门外，走不到这里；
      真正走得到的是 `config.json` 这类"结构合法、名字不敏感"的配置文件，
      它们必然是 `"key": "value"` 形态。只认这一种，误伤面最小。
      （不做 `KEY=value` 是刻意的：那会把代码里 `token = "..."` 这类
       普通赋值也卷进来，而它们多半是变量名复用，不是真凭据。）

    path 只用于日志/调试，不参与判断。
    """
    if not isinstance(text, str) or not text:
        return text, 0

    count = [0]

    def _sub(m):
        k = m.group("k")
        v = m.group("v")
        if not _SECRET_FIELD_RE.search(k):
            return m.group(0)
        if _looks_like_placeholder(v):
            return m.group(0)
        if not _looks_like_secret_value(v):
            return m.group(0)
        count[0] += 1
        return m.group("kq") + '"' + _mask_value(v) + '"'

    def _sub_sq(m):
        k = m.group("k")
        v = m.group("v")
        if not _SECRET_FIELD_RE.search(k):
            return m.group(0)
        if _looks_like_placeholder(v):
            return m.group(0)
        if not _looks_like_secret_value(v):
            return m.group(0)
        count[0] += 1
        return m.group("kq") + "'" + _mask_value(v) + "'"

    out = _SECRET_JSON_RE.sub(_sub, text)
    out = _SECRET_JSON_SQ_RE.sub(_sub_sq, out)
    return out, count[0]


def _config_path(project_dir):
    return os.path.join(project_dir, WHITELIST_FILE)


# ══════════════════════════════════════════════════════════════════
# Bash 输出用的「已知真值」收集 + 兜底脱敏（2026-09-23）
# ──────────────────────────────────────────────────────────────────
# ★ 为什么 Bash 需要**另外一套**判据：
#   Read/Grep/CodeReview 那套是"先看字段名再看值"，建立在**结构已知**的前提上。
#   但 Bash 是子进程 —— 它的输出形态完全不可预测（`cat config.json` 出来的就是
#   一坨 JSON 文本，`echo $KEY` 出来的是裸值，`env` 出来的是 KEY=value）。
#   而且命令可以写成任何样子（`python -c "print(open('.env').read())"`），
#   **解析命令本身是拦不住的**。
#
#   所以 Bash 走的是"结果侧"防线：**不看它怎么读的，只看输出里有没有我们
#   已知的真密钥值**。这样无论用 cat / python / node / base64 解码后打印，
#   只要那个字串出现在返回值里，就打码。
#
#   代价说清楚：只能兜住"**已知来源**的密钥"（本项目配置文件里的那些）。
#   别人项目里从未见过的密钥，靠 `mask_secrets_in_text` 的结构判据兜。
#   两层都要，谁都不能替代谁。
_SECRET_VALUE_CACHE = {}
_SECRET_VALUE_LOCK = threading.Lock()

# 收集范围：项目配置里所有"看起来像真密钥"的字符串值。
# 刻意**不看字段名** —— `cat config.json` 时 field name 就在旁边，
# 而 `echo $KEY` 时压根没有字段名。只看值形态，覆盖面更大。
_PROJECT_SECRET_FILES = ("config.json",)


def collect_project_secret_values(project_dir, max_files=_PROJECT_SECRET_FILES):
    """从项目配置文件里收集真实密钥值。返回 set()。

    ★ 缓存键是 (路径, mtime, size)，用户改了配置会自然失效。
    ★ 全程 try/except：这个文件读不到/坏了，最坏结果是"兜不住"，
      但**绝不能让 Bash 工具本身挂掉**（镶套层的稳定性优先于防护）。
    """
    if not project_dir:
        return set()
    cache_key = os.path.normpath(str(project_dir))
    try:
        sig = []
        for rel in max_files:
            p = os.path.join(project_dir, rel)
            st = os.stat(p)
            sig.append((rel, st.st_mtime, st.st_size))
    except Exception:
        sig = None

    with _SECRET_VALUE_LOCK:
        cached = _SECRET_VALUE_CACHE.get(cache_key)
        if cached and sig is not None and cached[0] == tuple(sig):
            return cached[1]

    values = set()
    try:
        for rel in max_files:
            p = os.path.join(project_dir, rel)
            if not os.path.isfile(p):
                continue
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            for v in _iter_strings(data):
                if len(v) >= 16 and _looks_like_secret_value(v):
                    values.add(v)
    except Exception:
        # 解析失败时返回已收集到的部分（可能为空）
        pass

    with _SECRET_VALUE_LOCK:
        if sig is not None:
            _SECRET_VALUE_CACHE[cache_key] = (tuple(sig), values)
    return values


def _iter_strings(obj, depth=0):
    """递归产出 JSON 里的所有字符串值（带深度与规模上限，防病态输入）。"""
    if depth > 12:
        return
    try:
        if isinstance(obj, str):
            yield obj
        elif isinstance(obj, dict):
            for v in obj.values():
                for s in _iter_strings(v, depth + 1):
                    yield s
        elif isinstance(obj, list):
            for v in obj[:500]:
                for s in _iter_strings(v, depth + 1):
                    yield s
    except Exception:
        return


def redact_output_secrets(text, project_dir):
    """Bash/子进程输出进模型前的最后一道：把**已知真值**打码。

    返回 (文本, 打码条数)。两层：
      ① 结构判据 `mask_secrets_in_text` —— 兜住未知来源的 `"api_key": "..."`
      ② 已知真值替换 —— 兜住 cat/echo/env/python 等任何形式打出来的本项目密钥

    ★ 为什么必须做 ① 之后再 ②：① 的输出里可能还有没被字段判据覆盖到的真值，
      顺序反了（先替换真值）会让 ① 的正则匹配到已被打码的半截字符串。
    """
    if not isinstance(text, str) or not text:
        return text, 0
    n = 0
    try:
        text, n = mask_secrets_in_text(text, "")
    except Exception:
        pass
    try:
        known = collect_project_secret_values(project_dir)
        for v in sorted(known, key=len, reverse=True):
            if v and v in text:
                text = text.replace(v, _mask_value(v))
                n += 1
    except Exception:
        pass
    return text, n


def load_whitelist_config(project_dir):
    """加载白名单配置，不存在则返回默认配置（project_only 模式）。"""
    cfg_path = _config_path(project_dir)
    default = {
        "enabled": True,
        "mode": "project_only",
        "directories": [],
    }
    if not os.path.isfile(cfg_path):
        return default
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Merge with defaults for backward compat
        for k, v in default.items():
            if k not in data:
                data[k] = v
        return data
    except Exception:
        return default


def save_whitelist_config(project_dir, config):
    """保存白名单配置。"""
    config_dir = os.path.join(project_dir, ".agentstudio")
    os.makedirs(config_dir, exist_ok=True)
    cfg_path = _config_path(project_dir)
    try:
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def get_allowed_dirs(project_dir):
    """获取所有允许访问的目录绝对路径列表。"""
    cfg = load_whitelist_config(project_dir)
    allowed = []

    # project_dir 始终允许
    try:
        allowed.append(os.path.abspath(project_dir))
    except Exception:
        pass

    # 白名单目录
    if cfg.get("mode") == "whitelist" and cfg.get("enabled"):
        for d in cfg.get("directories", []):
            try:
                abs_d = os.path.abspath(d)
                if os.path.isdir(abs_d) or os.path.isfile(abs_d):
                    allowed.append(abs_d)
                else:
                    # 路径不存在也加入，可能是用户预设的
                    allowed.append(abs_d)
            except Exception:
                pass

    return allowed


def is_path_allowed(path, project_dir):
    """检查路径是否在允许访问的范围内。

    Args:
        path: 要检查的路径（绝对路径）
        project_dir: 项目目录

    Returns:
        (allowed: bool, reason: str)
    """
    try:
        abs_path = os.path.abspath(path)
    except Exception as e:
        return False, f"路径无效: {e}"

    cfg = load_whitelist_config(project_dir)

    # 无限制模式
    if cfg.get("mode") == "unrestricted":
        return True, "unrestricted mode"

    # project_dir 始终允许
    try:
        abs_project = os.path.abspath(project_dir)
        if _is_inside(abs_path, abs_project):
            return True, "project directory"
    except Exception:
        pass

    # 白名单模式
    if cfg.get("mode") == "whitelist" and cfg.get("enabled"):
        for d in cfg.get("directories", []):
            try:
                abs_d = os.path.abspath(d)
                if _is_inside(abs_path, abs_d):
                    return True, f"whitelist: {d}"
            except Exception:
                continue
        return False, "路径不在白名单目录内"

    # project_only 模式（默认）
    return False, "路径不在项目目录内（当前为 project_only 模式）"


def _is_inside(path, parent):
    """判断 path 是否在 parent 目录内（或等于 parent）。"""
    # 规范化路径
    path = os.path.normpath(path)
    parent = os.path.normpath(parent)

    # Windows 下不区分大小写
    try:
        if os.name == "nt":
            path = path.lower()
            parent = parent.lower()
    except Exception:
        pass

    if path == parent:
        return True

    # 确保 parent 以分隔符结尾，避免前缀误匹配
    # 例如 parent="C:\\test" 不应匹配 "C:\\test2"
    if not parent.endswith(os.sep):
        parent_with_sep = parent + os.sep
    else:
        parent_with_sep = parent

    return path.startswith(parent_with_sep)


def resolve_path(path, project_dir, require_allowed=True):
    """解析路径并检查权限。

    规则：
    - 如果 path 是绝对路径，直接使用
    - 如果 path 是相对路径，拼接到 project_dir 下
    - 然后检查是否在允许范围内

    Args:
        path: 输入路径（绝对或相对）
        project_dir: 项目目录
        require_allowed: 是否要求路径在白名单内（默认 True）

    Returns:
        (resolved_path: str, error: str or None)
    """
    if not path:
        return None, "路径不能为空"

    try:
        if os.path.isabs(path):
            # 绝对路径直接使用
            resolved = os.path.normpath(path)
        else:
            # 相对路径拼接到 project_dir
            resolved = os.path.normpath(os.path.join(project_dir, path))
    except Exception as e:
        return None, f"路径解析失败: {e}"

    if require_allowed:
        allowed, reason = is_path_allowed(resolved, project_dir)
        if not allowed:
            return None, f"访问被拒绝：{reason}。如需访问此路径，请在白名单配置中添加对应目录。"

    # ── 敏感文件硬闸（在目录白名单【之后】判，两关都过才放行）──
    #   放在这里是因为所有文件工具（Read/Write/Edit/MultiEdit/DeleteFile/
    #   Glob/Grep）都汇聚到这一个函数。逐个工具去加拦截迟早会漏掉新增的那个，
    #   而漏掉一次密钥就已经进了模型上下文 —— 能力边界必须收在收口处。
    blocked, why = check_sensitive_path(resolved)
    if blocked:
        return None, (f"访问被拒绝：{why}。\n"
                      f"这是硬性规则，换路径/换工具都读不到，请不要反复重试；"
                      f"如果你确实需要里面的配置项，请让用户自己填到项目配置里。")

    return resolved, None


def add_directory(project_dir, dir_path):
    """添加目录到白名单。"""
    cfg = load_whitelist_config(project_dir)
    abs_path = os.path.abspath(dir_path)

    if "directories" not in cfg:
        cfg["directories"] = []

    # 去重
    norm_path = os.path.normpath(abs_path)
    for d in cfg["directories"]:
        if os.path.normpath(d) == norm_path:
            return True, "目录已在白名单中"

    cfg["directories"].append(abs_path)
    cfg["mode"] = "whitelist"  # 自动切换到 whitelist 模式
    cfg["enabled"] = True

    save_whitelist_config(project_dir, cfg)
    return True, "已添加"


def remove_directory(project_dir, dir_path):
    """从白名单移除目录。"""
    cfg = load_whitelist_config(project_dir)
    abs_path = os.path.abspath(dir_path)
    norm_path = os.path.normpath(abs_path)

    if "directories" not in cfg:
        return True, "目录不在白名单中"

    original = cfg["directories"]
    cfg["directories"] = [d for d in original if os.path.normpath(d) != norm_path]

    if len(cfg["directories"]) == 0 and cfg.get("mode") == "whitelist":
        cfg["mode"] = "project_only"  # 没有白名单目录时退回 project_only

    save_whitelist_config(project_dir, cfg)
    return True, "已移除"


def set_mode(project_dir, mode):
    """设置访问模式：project_only | whitelist | unrestricted"""
    if mode not in ("project_only", "whitelist", "unrestricted"):
        return False, f"无效模式: {mode}"

    cfg = load_whitelist_config(project_dir)
    cfg["mode"] = mode
    cfg["enabled"] = True

    save_whitelist_config(project_dir, cfg)
    return True, f"已切换到 {mode} 模式"

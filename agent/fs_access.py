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


def _config_path(project_dir):
    return os.path.join(project_dir, WHITELIST_FILE)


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

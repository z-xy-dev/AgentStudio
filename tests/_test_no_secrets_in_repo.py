"""仓库级密钥守卫 —— 2026-09-29

为什么补这条：
    2026-09-29 全项目复查时扫出 **真密钥明文写进了 CHANGELOG.md**
    （脱敏功能的说明段落里，把真 key 当成了示例值），而且已经提交并推送。
    同一条真 key 还被当测试夹具写进了 tests/_test_read_path_leaks.py（8 处）。

    fs_access.py 的注释里其实早就写过这条教训（"注释里一律只写形态，不写真值"），
    但那只是**给人看的文字**，没有任何东西在机器层面拦住它 ——
    于是同样的事故换了个文件又发生一次。教训：**教训不落成断言就等于没教训**。

本守卫做什么：
    扫 git 已跟踪的所有文本文件，凡命中真实密钥形态（sk- + 32 位十六进制等）
    的值，必须在下面的白名单里显式登记为"假值"；否则直接判失败。

为什么不直接"扫到就红"：
    测试夹具本来就需要一个"长得像真密钥"的值来验证脱敏逻辑。
    所以做法是**白名单制**：想用假值，就在这里登记一行并说明它是编的。
    这样新增夹具是有成本的、会被人看见的，而不是随手贴一个真 key。

运行： python tests/_test_no_secrets_in_repo.py
"""
import os
import re
import io
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  FAIL  " + name + ("  -> " + str(extra) if extra else ""))


# ── 判据：真实密钥形态 ────────────────────────────────────────────────
# 只认"厂商前缀 + 足够长的随机段"，避免把模型名/变量名误判成密钥。
PATTERNS = {
    "openai/兼容档(sk-)": re.compile(r"sk-[0-9a-fA-F]{32}"),
    "anthropic(sk-ant-)": re.compile(r"sk-ant-[A-Za-z0-9\-_]{20,}"),
    "tavily(tvly-)": re.compile(r"tvly-[A-Za-z0-9\-]{16,}"),
    "groq(gsk_)": re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    "xai(xai-)": re.compile(r"xai-[A-Za-z0-9]{20,}"),
}

# ── 白名单：显式登记为"编造的假值" ────────────────────────────────────
# 新增夹具请在这里登记。★ 登记时必须写清它为什么是假的，
#   否则下一个人看到的就是一个"看起来很真的字符串"。
DECLARED_FAKE = {
    # 全部是 0/bad/c0de 拼出来的，肉眼可辨；长度/形态与真 key 一致，够测脱敏。
    "sk-0badc0de0badc0de0badc0de0badc0de": "示例假值（bad code 的 hex 拼法）",
    # 字母表顺序排列，一看就是手打的占位
    "tvly-abcdefghijklmnop123456": "示例假值（abcdefg…顺序）",
    "gsk_FZabcdefghijklmnop12345678": "示例假值（FZ + abcdefg…顺序）",
    "xoxb-1234567890-abcdefghijklmnop": "示例假值（1234567890 + abcdefg…顺序）",
    "sk-0123456789abcdef0123456789abcdef": "示例假值（0-9a-f 顺序）",
    "sk-0123456789abcde": "示例假值（_test_session_state 用的短占位）",
}

# 这些路径天然含密钥或产物，不参与扫描
SKIP_DIRS = {".git", "__pycache__", "node_modules", "data",
             "tool_outputs_archive", ".agentstudio", ".smoke_shots", ".trash"}
SKIP_FILES = {"config.json",               # 真 key 的合法存放处（且已在 .gitignore 范畴）
              "config.example.json"}
SCAN_EXT = {".py", ".js", ".json", ".md", ".html", ".css", ".bat",
            ".txt", ".yml", ".yaml", ".example"}


def _tracked_files():
    """只扫 git 已跟踪的文件 —— 扫工作区会把未跟踪的临时产物算进来。"""
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT,
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        if out.returncode == 0 and out.stdout.strip():
            return [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
    except Exception:
        pass
    # 退化：手工 walk（拿不到 git 时也不能不扫）
    res = []
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            res.append(os.path.relpath(os.path.join(dp, f), ROOT))
    return res


def main():
    print("仓库级密钥守卫 —— 回归测试")
    print("=" * 66)

    files = _tracked_files()
    scanned = 0
    offenders = []
    fake_hits = []

    for rel in files:
        parts = rel.replace("\\", "/").split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]):
            continue
        if os.path.basename(rel) in SKIP_FILES:
            continue
        if os.path.splitext(rel)[1].lower() not in SCAN_EXT:
            continue
        full = os.path.join(ROOT, rel)
        if not os.path.isfile(full):
            continue
        try:
            text = io.open(full, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        scanned += 1
        for label, pat in PATTERNS.items():
            for m in pat.finditer(text):
                val = m.group(0)
                # 已登记的假值：放行，但记一笔，好让人知道它在哪
                if val in DECLARED_FAKE:
                    fake_hits.append("%s: %s" % (rel, val[:16]))
                    continue
                line_no = text.count("\n", 0, m.start()) + 1
                offenders.append("%s:%d  [%s]  %s…" % (rel, line_no, label, val[:12]))

    print("\n== 1. 扫描覆盖面 ==")
    check("确实扫到了文件（不是空扫）", scanned >= 50, "scanned=%d" % scanned)

    print("\n== 2. 真密钥不得出现在仓库里 ==")
    check("没有未登记的真密钥形态值", not offenders, "; ".join(offenders[:6]))

    print("\n== 3. 白名单自证 ==")
    # 白名单不能变成"什么都放行的后门"：条目必须是明确的编造值，
    # 且不能出现真实厂商密钥的高熵形态而没有说明。
    check("白名单每条都写了它是假的理由",
          all(isinstance(v, str) and v.strip() for v in DECLARED_FAKE.values()))
    check("白名单规模受控（不是无限扩容的后门）",
          len(DECLARED_FAKE) <= 12, "size=%d" % len(DECLARED_FAKE))

    print("\n== 4. 反向自测：真值形态一定会被抓到 ==")
    # ★ 守卫自己也要能被测：造一个"看起来很真"的值，确认扫描逻辑认得出来。
    #   但**不能在源码里写字面量** —— 本文件自己也在扫描范围内，
    #   写一个真值形态的字面量会让它把自己抓出来（第一版就踩了这个自指坑）。
    #   所以运行时拼：32 位十六进制、无可读规律，源码里不留任何真值形态。
    _probe = '{"api_key": "sk-%s"}' % "".join("%x" % ((i * 13 + 7) % 16)
                                              for i in range(32))
    _caught = bool(PATTERNS["openai/兼容档(sk-)"].search(_probe))
    check("随机 hex 形态会被判据命中（守卫确实在工作）", _caught)

    if fake_hits:
        print("\n  [已登记的假值夹具] %d 处" % len(fake_hits))
        for h in fake_hits[:8]:
            print("     " + h)

    print("\n汇总: %d 通过, %d 失败" % (ok, fail))
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())

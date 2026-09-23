"""_test_tool_archive.py — 工具输出「转存而非截断」（2026-09-23）

## 要守住的契约

对标 Cursor 的 Dynamic Context Discovery：
    "write the output to a file and give the agent the ability to read it ...
     This has resulted in fewer unnecessary summarizations."

本项目旧做法是**截断**（丢中间），信息不可逆丢失 —— 模型事后想要那段内容
毫无办法，只能整份重读（再被截一次）或猜。

新做法：完整内容落盘成项目内文件，上下文里只留
「头尾预览 + 归档路径 + 取回方式（Grep 定位 → Read 带 offset 精读）」。

## 四条必须成立的底线

1. **内容一个字不丢**：落盘文件里必须能原样找到原始内容（含中间段）。
2. **能真的取回**：模拟"模型拿路径去 Read"这条路径，读回的中间片段与原文一致。
3. **不炸**：project_dir 为空 / 目录不可写 / 内容为空 → 返回 None，绝不抛异常。
4. **不重复落盘**：同一份内容转存两次 → 命中同一文件（避免长会话反复写盘）。
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import tool_archive  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, extra=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   " + name)
    else:
        FAIL += 1
        print("  FAIL " + name + ("" if extra is None else "  → " + repr(extra)))


def blk_1_roundtrip():
    print("[1] 转存 → 取回：内容一个字不丢")
    d = tempfile.mkdtemp(prefix="_tmp_archive_")
    try:
        # 构造"中间有独一无二标记"的长内容 —— 用重复字符串做夹具会让
        # "中间被丢了"这个缺陷看不出来（截断后头尾拼接仍能命中标记）。
        marker = "ZZ_MIDDLE_MARKER_9f3a_ZZ"
        content = "HEAD_" + ("a" * 6000) + marker + ("b" * 6000) + "_TAIL"
        res = tool_archive.store_tool_output(d, "conv1", "Read", content, tool_id="t1")
        check("store 返回了结果", isinstance(res, dict), res)
        if not isinstance(res, dict):
            return
        check("返回了相对路径", bool(res.get("rel")), res)
        check("路径落在项目内（fs_access 白名单可读的前提）",
              not str(res["rel"]).startswith("..") and not os.path.isabs(res["rel"]),
              res.get("rel"))
        check("文件真的存在", os.path.isfile(res["path"]))

        raw = open(res["path"], encoding="utf-8").read()
        check("落盘内容含唯一中间标记（没有被截断掉）", marker in raw)
        check("落盘内容含原文首尾", "HEAD_" in raw and "_TAIL" in raw)
        check("落盘内容含调用 id（便于人肉追溯）", "t1" in raw)
        check("记录了原始字符数", str(len(content)) in raw)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def blk_2_read_back():
    print("[2] 能真的取回：模拟模型「拿路径 → Read 带 offset 精读」")
    d = tempfile.mkdtemp(prefix="_tmp_archive_")
    try:
        marker = "ZZ_MIDDLE_MARKER_9f3a_ZZ"
        content = "".join("line %d\n" % i for i in range(2000))
        target_line = 1500
        content = content.replace("line %d\n" % target_line, marker + "\n")
        res = tool_archive.store_tool_output(d, "conv1", "Bash", content)
        check("转存成功", bool(res), res)
        if not res:
            return
        # 模拟 Grep：在归档文件里定位标记所在行
        lines = open(res["path"], encoding="utf-8").read().splitlines()
        hit = [i for i, l in enumerate(lines) if marker in l]
        check("Grep 能在归档里定位到标记", len(hit) == 1, hit)
        if hit:
            # 模拟 Read 带 offset/limit（offset 从 1 开始）
            seg = lines[hit[0]:hit[0] + 1]
            check("Read 按行号取回的就是那段原文",
                  seg and seg[0].strip() == marker, seg)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def blk_3_no_throw():
    print("[3] 失败必须返回 None，绝不抛异常（否则会把用户的任务带崩）")
    # 空内容
    check("空内容 → None", tool_archive.store_tool_output(".", "c", "X", "") is None)
    check("非字符串 → None", tool_archive.store_tool_output(".", "c", "X", None) is None)
    # project_dir 为非法路径（Windows 下 ':' 之后是非法字符序列）
    bad = tool_archive.store_tool_output("Z:\\definitely\\not\\here\\nope",
                                         "c", "X", "y" * 5000)
    check("不可写路径 → None（不抛异常）", bad is None, bad)


def blk_4_dedup():
    print("[4] 同一份内容不重复落盘（长会话反复瘦身时避免写盘风暴）")
    d = tempfile.mkdtemp(prefix="_tmp_archive_")
    try:
        content = "x" * 5000 + "UNIQUE_" + "y" * 5000
        a = tool_archive.store_tool_output(d, "conv1", "Read", content)
        b = tool_archive.store_tool_output(d, "conv1", "Read", content)
        check("两次都成功", bool(a) and bool(b))
        if not (a and b):
            return
        check("第二次命中同一路径", a["rel"] == b["rel"], (a["rel"], b["rel"]))
        check("第二次标了 reused", b.get("reused") is True, b.get("reused"))
        n = len([f for f in os.listdir(tool_archive.archive_root(d))
                 if f.endswith(".txt")])
        check("磁盘上只有一个文件", n == 1, n)
        # 不同会话 → 各自一份（会话 id 参与文件名，便于按会话排查）
        c = tool_archive.store_tool_output(d, "conv2", "Read", content)
        check("换会话 → 另存一份（文件名带会话短码）",
              c and c["rel"] != a["rel"] and "conv2" in os.path.basename(c["rel"]),
              c and c.get("rel"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def blk_5_stub_wording():
    print("[5] 占位符措辞：必须说「可完整取回」，不能说「已截断」")
    content = ("A" * 5000) + "MID" + ("B" * 5000)
    stub = tool_archive.build_stub("tool_outputs_archive/toolout_x.txt", content,
                                   head_chars=300, tail_chars=200)
    check("含归档路径", "tool_outputs_archive/toolout_x.txt" in stub)
    check("含取回方式（Grep）", "Grep" in stub)
    check("含取回方式（Read offset/limit）", "offset" in stub)
    check("明确说未截断 / 可完整取回", ("完整" in stub) and ("已截断" not in stub), stub[:200])
    check("头尾预览都在", stub.rstrip().endswith("B" * 20), stub[-60:])


def blk_6_preview():
    print("[6] 预览：短内容原样、长内容头尾都留且中间标注")
    check("短内容原样返回", tool_archive.preview("hello", 100, 100) == "hello")
    long = "S" * 900 + "TAILTAIL"
    p = tool_archive.preview(long, 100, 50)
    check("长内容以开头起头", p.startswith("S"))
    check("长内容以结尾收尾", p.endswith("TAILTAIL"), p[-20:])
    check("中间有省略标注", "已完整存盘" in p, p[:400])


def blk_7_oversize_guard():
    print("[7] 单份超上限时截存，但必须显式标注（不许假装完整）")
    d = tempfile.mkdtemp(prefix="_tmp_archive_")
    try:
        old = tool_archive.MAX_ENTRY_CHARS
        tool_archive.MAX_ENTRY_CHARS = 5000   # 临时压低，避免真的写 3MB
        try:
            res = tool_archive.store_tool_output(d, "c", "X", "z" * 20000)
            check("仍成功并标 truncated", res and res.get("truncated") is True, res)
            if res:
                raw = open(res["path"], encoding="utf-8").read()
                check("页眉明确警告只保留开头", "只保留了**开头部分**" in raw, raw[:600])
                check("记录了真实原始字符数", "20000" in raw)
        finally:
            tool_archive.MAX_ENTRY_CHARS = old
    finally:
        shutil.rmtree(d, ignore_errors=True)


def blk_8_cleanup():
    print("[8] 目录总量超上限时清理最老文件（归档不许变成磁盘黑洞）")
    d = tempfile.mkdtemp(prefix="_tmp_archive_")
    try:
        root = tool_archive.archive_root(d)
        os.makedirs(root, exist_ok=True)
        old_total = tool_archive.MAX_TOTAL_BYTES
        tool_archive.MAX_TOTAL_BYTES = 4000   # 临时压低到 4KB
        try:
            # 手写 6 个 1KB 文件，模拟"目录已经很大"
            for i in range(6):
                p = os.path.join(root, "f%d.txt" % i)
                with open(p, "w", encoding="utf-8") as f:
                    f.write("q" * 1000)
                os.utime(p, (1000000 + i, 1000000 + i))  # 递增 mtime
            check("清理前有 6 个文件",
                  len([f for f in os.listdir(root) if f.endswith(".txt")]) == 6)
            tool_archive._cleanup_if_needed(root)
            left = sorted(f for f in os.listdir(root) if f.endswith(".txt"))
            check("超限后被清理到 80% 以下", len(left) <= 4, left)
            check("清掉的是最老的（f0/f1 优先）", "f0.txt" not in left, left)
            check("最新的那个还在", "f5.txt" in left, left)
        finally:
            tool_archive.MAX_TOTAL_BYTES = old_total
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    print("=== _test_tool_archive ===")
    blk_1_roundtrip()
    blk_2_read_back()
    blk_3_no_throw()
    blk_4_dedup()
    blk_5_stub_wording()
    blk_6_preview()
    blk_7_oversize_guard()
    blk_8_cleanup()
    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

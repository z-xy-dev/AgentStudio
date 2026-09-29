"""把 docs/项目说明书.md 渲染成一份带样式的 HTML（供预览/自检）。
用法：python scripts/_render_manual.py
输出：docs/项目说明书.html
"""
import io
import os

from markdown_it import MarkdownIt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根
SRC = os.path.join(ROOT, "docs", "项目说明书.md")
OUT = os.path.join(ROOT, "docs", "项目说明书.html")

md = MarkdownIt("commonmark", {"html": True, "linkify": True}).enable("table")

CSS = """
:root{--bg:#fff;--fg:#1f2328;--muted:#59636e;--border:#d1d9e0;--accent:#0969da;
      --code-bg:#f6f8fa;--quote:#d0d7de;--maxw:920px}
*{box-sizing:border-box}
body{margin:0;background:#f6f8fa;color:var(--fg);
  font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  line-height:1.75;font-size:16px}
main{max-width:var(--maxw);margin:0 auto;background:var(--bg);
  padding:48px 56px 80px;box-shadow:0 0 24px rgba(0,0,0,.06)}
h1,h2,h3,h4{line-height:1.3;font-weight:700;margin:1.6em 0 .6em}
h1{font-size:2em;border-bottom:2px solid var(--border);padding-bottom:.3em;margin-top:0}
h2{font-size:1.5em;border-bottom:1px solid var(--border);padding-bottom:.25em;margin-top:2em}
h3{font-size:1.2em}
h4{font-size:1.05em;color:#333}
hr{border:0;border-top:1px solid var(--border);margin:2.5em 0}
p{margin:.8em 0}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
img{max-width:100%;height:auto;display:block;margin:1em auto;
  border:1px solid var(--border);border-radius:8px;
  box-shadow:0 2px 10px rgba(0,0,0,.08)}
code{background:var(--code-bg);padding:.15em .4em;border-radius:5px;
  font-size:.88em;font-family:ui-monospace,Consolas,"Courier New",monospace}
pre{background:var(--code-bg);padding:14px 16px;border-radius:8px;overflow:auto;
  border:1px solid var(--border)}
pre code{background:none;padding:0;font-size:.86em}
blockquote{margin:1em 0;padding:.4em 1em;color:var(--muted);
  border-left:4px solid var(--quote);background:#fafbfc}
table{border-collapse:collapse;width:100%;margin:1.2em 0;font-size:.94em;table-layout:auto}
th,td{border:1px solid var(--border);padding:8px 12px;text-align:left;vertical-align:top;
  word-break:break-word}
th{background:#f6f8fa;font-weight:600;white-space:nowrap}
td:first-child{white-space:nowrap}
tr:nth-child(even){background:#fbfcfd}
ul,ol{padding-left:1.6em}
li{margin:.25em 0}
@media(max-width:700px){main{padding:24px 18px}h1{font-size:1.5em}}
"""


def main():
    text = io.open(SRC, encoding="utf-8").read()
    body = md.render(text)
    html = (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
        "<title>AgentStudio 项目说明书</title>\n"
        "<style>" + CSS + "</style>\n</head>\n<body>\n<main>\n"
        + body
        + "\n</main>\n</body>\n</html>\n"
    )
    io.open(OUT, "w", encoding="utf-8", newline="\n").write(html)
    print("生成:", OUT, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    main()

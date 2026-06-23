# -*- coding: utf-8 -*-
"""
成稿导出 (export.py) —— `nv export`，把 Markdown 章节导出为可直接阅读的 .txt
==============================================================================
把 `章节/第NNN章-标题.md` 清洗成「干净正文」的纯文本，落到一个**单独的书名文件夹**
（默认 `<项目>/<书名>txt/`），既出**逐章 txt**，也出一份**全本合订 txt**——
手机阅读器 / Windows 记事本 / Kindle 推送都能直接读。

它做的清洗（让 txt「能直接读」）：
  · 去掉 frontmatter（--- … --- 元数据块）
  · 章首换成干净标题行 `第NNN章 标题`（取 frontmatter 的 章节+标题，阅读器易识别目录）
  · 去 Markdown 标记：**粗体**/*斜体*/`代码`/[文字](链接)/> 引用/# 标题号/列表符
  · 分隔线 ---/***/* * * → 居中场景分隔 `　　＊　＊　＊`
  · 段落首行可选全角缩进 `　　`（默认开，--no-indent 关）
  · 多空行折叠为一个空行

真相源仍是 Markdown；导出是**派生只读产物**，可随时重建，绝不反向污染章节。

用法：
  uv run 工具/export.py                      # 全书 → 逐章 txt + 全本合订
  uv run 工具/export.py --at 27              # 只导第27章
  uv run 工具/export.py --from 1 --to 30     # 导一段区间
  uv run 工具/export.py --single             # 只出一份全本合订 txt
  uv run 工具/export.py --no-merge           # 只出逐章、不出合订
  uv run 工具/export.py --no-indent          # 段首不加全角缩进
  uv run 工具/export.py --title 我，启迪魔导师 # 手动指定书名（决定文件夹名）
  uv run 工具/export.py --folder 导出txt      # 自定义文件夹名
  uv run 工具/export.py --encoding utf8|utf8-bom|gbk   # 编码（默认 utf8-bom，Win 记事本友好）
  uv run 工具/export.py --out H:/某处          # 指定输出父目录（默认=项目根）

可在 config.toml 加 [export] 段设默认：folder_suffix / indent / merge / encoding。
"""
import argparse, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import validate  # noqa: E402  复用 chapter_files / parse_frontmatter
import nvlib     # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

SCENE_BREAK = "　　＊　＊　＊"   # 场景分隔（替代 Markdown 水平分隔线）
_ILLEGAL = r'[\\/:*?"<>|]'      # Windows 文件名非法字符


# ---------- 书名解析（决定文件夹名） ----------
def book_title():
    """猜书名：进度.md / 大纲总纲 / 各设定文件标题里的《…》；都没有则用项目目录名。"""
    for rel in ("进度.md", "大纲/总纲.md", "设定/世界观.md", "设定/人物.md"):
        p = nvlib.ppath(rel)
        if os.path.exists(p):
            try:
                head = open(p, encoding="utf-8").read(2000)
            except Exception:
                continue
            m = re.search(r"《([^》]+)》", head)
            if m:
                return m.group(1).strip()
    return os.path.basename(nvlib.project().rstrip("/\\"))


def sanitize(name):
    """清掉 Windows 文件名非法字符，便于做文件夹名/文件名。"""
    name = re.sub(_ILLEGAL, "", name)
    return name.strip().strip(".") or "未命名"


# ---------- 正文清洗 ----------
def strip_frontmatter(text):
    return re.sub(r"\A\s*---\s*\n.*?\n---\s*\n?", "", text, count=1, flags=re.S)


def clean_inline(line):
    """去掉一行里的行内 Markdown 标记，保留文字本身。"""
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)        # 图片
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)    # [文字](链接) → 文字
    line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)             # **粗**
    line = re.sub(r"__(.+?)__", r"\1", line)                 # __粗__
    line = re.sub(r"(?<!\*)\*(?!\*)([^*\n]+?)\*(?!\*)", r"\1", line)  # *斜*
    line = re.sub(r"`([^`]*)`", r"\1", line)                 # `代码`
    line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)            # # 标题号
    line = re.sub(r"^\s{0,3}>\s?", "", line)                 # > 引用
    line = re.sub(r"^\s{0,3}[-*+]\s+", "", line)             # 无序列表符
    line = re.sub(r"^\s{0,3}\d+\.\s+", "", line)             # 有序列表符
    return line.rstrip()


def is_hr(line):
    return bool(re.match(r"^\s*([-*_=]\s*){3,}\s*$", line)) or \
        bool(re.match(r"^\s*(＊\s*){2,}$", line))


def clean_body(text, title_line, indent=True):
    """把一章 Markdown 正文清洗成可读纯文本（不含 frontmatter）。"""
    text = strip_frontmatter(text)
    lines = text.splitlines()
    # 丢掉与本章标题等价的首个 Markdown 标题行（# 第NNN章 〔标题〕），用干净标题替代
    out, dropped_heading, in_fence = [], False, False
    for ln in lines:
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            out.append(ln); continue
        if not dropped_heading and re.match(r"^\s*#{1,6}\s*第?\s*\d", ln):
            dropped_heading = True
            continue
        if is_hr(ln):
            out.append("\x00HR\x00"); continue
        out.append(clean_inline(ln))

    # 折叠空行 / 把 HR 标记变场景分隔；段首缩进
    result, blank = [], 0
    for ln in out:
        if ln == "\x00HR\x00":
            while result and result[-1] == "":
                result.pop()
            if result and result[-1] == SCENE_BREAK:  # 连续分隔线只保留一个
                blank = 1
                continue
            result.append("")
            result.append(SCENE_BREAK)
            result.append("")
            blank = 1
            continue
        if ln.strip() == "":
            blank += 1
            continue
        if blank and result:
            result.append("")
        blank = 0
        if indent and not ln.startswith("　"):
            ln = "　　" + ln.lstrip()
        result.append(ln)

    body = "\n".join(result).strip("\n")
    return f"{title_line}\n\n{body}\n"


def title_for(num, fm, basename):
    """章标题行：优先 frontmatter 章节+标题；回退文件名解析。"""
    chap = fm.get("章节", "").strip()
    name = fm.get("标题", "").strip()
    if not chap:
        chap = f"第{num:03d}章"
    if not name:
        m = re.search(r"第\d+章[-_\s]*(.+?)\.md$", basename)
        name = m.group(1).strip() if m else ""
    return f"{chap} {name}".strip()


# ---------- 写文件（带编码选择） ----------
def write_text(path, text, encoding):
    enc, errors = {
        "utf8": ("utf-8", "strict"),
        "utf8-bom": ("utf-8-sig", "strict"),
        "gbk": ("gbk", "replace"),
    }.get(encoding, ("utf-8-sig", "strict"))
    # txt 用 CRLF 换行，Windows 记事本/老阅读器更稳
    data = text.replace("\r\n", "\n").replace("\n", "\r\n")
    with open(path, "w", encoding=enc, errors=errors, newline="") as f:
        f.write(data)


def main():
    ap = argparse.ArgumentParser(description="导出可直接阅读的 txt 到单独书名文件夹")
    ap.add_argument("--at", type=int, default=None, help="只导某一章")
    ap.add_argument("--from", dest="frm", type=int, default=None, help="区间起（含）")
    ap.add_argument("--to", type=int, default=None, help="区间止（含）")
    ap.add_argument("--single", action="store_true", help="只出全本合订，不出逐章")
    ap.add_argument("--no-merge", dest="merge", action="store_false", help="不出全本合订")
    ap.add_argument("--no-indent", dest="indent", action="store_false", help="段首不加全角缩进")
    ap.add_argument("--title", default=None, help="手动指定书名（决定文件夹/合订名）")
    ap.add_argument("--folder", default=None, help="自定义输出文件夹名")
    ap.add_argument("--out", default=None, help="输出父目录（默认=项目根）")
    ap.add_argument("--encoding", default=None,
                    choices=["utf8", "utf8-bom", "gbk"], help="编码（默认 utf8-bom）")
    ap.set_defaults(merge=None, indent=None)
    a = ap.parse_args()

    # 默认值（config[export] > 内置）
    indent = a.indent if a.indent is not None else \
        (nvlib.conf("export", "indent", "true") != "false")
    merge = a.merge if a.merge is not None else \
        (nvlib.conf("export", "merge", "true") != "false")
    encoding = a.encoding or nvlib.conf("export", "encoding", "utf8-bom")
    suffix = nvlib.conf("export", "folder_suffix", "txt")

    title = (a.title or book_title()).strip()
    folder_name = a.folder or f"{sanitize(title)}{suffix}"
    parent = os.path.abspath(a.out) if a.out else nvlib.project()
    outdir = os.path.join(parent, folder_name)
    os.makedirs(outdir, exist_ok=True)

    # 选章
    files = validate.chapter_files()
    if not files:
        print("章节/ 下没有可导出的章节（第*.md）。"); return
    if a.at is not None:
        files = [t for t in files if t[0] == a.at]
    elif a.frm is not None or a.to is not None:
        lo = a.frm if a.frm is not None else 0
        hi = a.to if a.to is not None else 10**9
        files = [t for t in files if lo <= t[0] <= hi]
    if not files:
        print("没有匹配到要导出的章节。"); return

    print(f"📖 书名：《{title}》　→　文件夹：{os.path.relpath(outdir, parent) if a.out else folder_name}/")
    print(f"   编码：{encoding}　段首缩进：{'是' if indent else '否'}　"
          f"逐章：{'否(--single)' if a.single else '是'}　合订：{'是' if merge else '否'}\n")

    chapters, n_ok = [], 0
    for num, path, base in files:
        raw = open(path, encoding="utf-8").read()
        fm = validate.parse_frontmatter(raw)
        tline = title_for(num, fm, base)
        body = clean_body(raw, tline, indent=indent)
        chapters.append((num, tline, body))
        if not a.single:
            fname = sanitize(tline) + ".txt"
            write_text(os.path.join(outdir, fname), body, encoding)
            n_ok += 1

    if not a.single:
        print(f"✅ 逐章导出 {n_ok} 章 → {folder_name}/")

    if merge or a.single:
        head = f"《{title}》\n\n"
        merged = head + ("\n\n\n".join(b for _, _, b in chapters)) + "\n"
        mname = f"《{sanitize(title)}》全本.txt"
        write_text(os.path.join(outdir, mname), merged, encoding)
        wc = sum(len(b) for _, _, b in chapters)
        print(f"✅ 全本合订 {len(chapters)} 章（约 {wc} 字）→ {folder_name}/{mname}")

    print(f"\n📂 输出目录：{outdir}")


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""
套路库 / 结构模板 (tropes.py) —— 让用户"选套路"开书
====================================================
工具/tropes/<题材>.md      每题材一套套路(## 套路名 + 一句话/爽点/桥段/避坑/可挂)
工具/structures/<名>.md    结构模板(黄金三章/长篇卷结构/爽文节奏)

子命令：
  trope list [题材]            列出某题材(或当前题材)的全部套路名
  trope show <套路名> [题材]   看某套路详情（跨题材模糊匹配）
  trope pick [题材] [--n 3]    抽一组兼容套路+通用骨架，给开书定方向
  structure list               列出结构模板
  structure show <名>          看某结构模板

用法：
  uv run 工具/tropes.py trope list 东方玄幻
  uv run 工具/tropes.py trope pick 重生爽文 --n 3
  uv run 工具/tropes.py structure show 黄金三章
"""
import argparse, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402

TROPES = os.path.join(HERE, "tropes")
STRUCT = os.path.join(HERE, "structures")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def genres():
    if not os.path.isdir(TROPES):
        return []
    return sorted(f[:-3] for f in os.listdir(TROPES) if f.endswith(".md"))


def current_genre():
    return nvlib.conf("style", "genre", "") or ""


def parse_tropes(text):
    """## 套路名 → {name: body}。"""
    out, name, buf = {}, None, []
    for ln in text.splitlines():
        if ln.startswith("## "):
            if name:
                out[name] = "\n".join(buf).strip()
            name = ln[3:].strip(); buf = []
        elif name:
            buf.append(ln)
    if name:
        out[name] = "\n".join(buf).strip()
    return out


def load_genre_tropes(genre):
    p = os.path.join(TROPES, f"{genre}.md")
    if not os.path.exists(p):
        return {}
    return parse_tropes(open(p, encoding="utf-8").read())


def trope_list(genre):
    genre = genre or current_genre()
    if not genre:
        print("先指定题材或 nv genre set；现有套路库：" + str(genres())); return
    tr = load_genre_tropes(genre)
    if not tr:
        print(f"找不到 工具/tropes/{genre}.md。现有：{genres()}"); return
    print(f"# 套路库 · {genre}（{len(tr)} 条）\n")
    for name, body in tr.items():
        first = next((l for l in body.splitlines() if l.strip()), "").lstrip("- ")
        print(f"- **{name}**　{first[:60]}")
    print(f"\n看详情：nv trope show <套路名>　｜　抽组合：nv trope pick {genre}")


def trope_show(name, genre):
    cands = [genre] if genre else ([current_genre()] + genres() if current_genre() else genres())
    for g in dict.fromkeys([c for c in cands if c]):
        tr = load_genre_tropes(g)
        for tn, body in tr.items():
            if name == tn or name in tn:
                print(f"# 【{g}】{tn}\n\n{body}"); return
    print(f"未找到套路「{name}」。先 nv trope list <题材> 看有哪些。")


def trope_pick(genre, n):
    genre = genre or current_genre()
    tr = load_genre_tropes(genre)
    common = load_genre_tropes("通用")
    if not tr:
        print(f"找不到 {genre} 套路库。现有：{genres()}"); return
    # 无随机源（环境禁 random）：取题材前 n 条 + 通用骨架，作为可改的起手组合
    names = list(tr.keys())[:max(1, n)]
    print(f"# 开书套路建议 · {genre}\n")
    print(f"**主套路组合（{len(names)}）**：{' + '.join(names)}\n")
    for nm in names:
        body = tr[nm]
        hook = ""
        for l in body.splitlines():
            if "爽点" in l:
                hook = l.strip().lstrip("- "); break
        print(f"- **{nm}**　{hook}")
    if common:
        base = list(common.keys())
        pick_common = [c for c in ("爽点引擎（番茄三板斧的可控版）", "三幕骨架（任何长度通用）",
                                    "钩子轮换（防千章一面）", "反派塑造") if c in common][:3]
        if pick_common:
            print(f"\n**叠加通用骨架**：{' + '.join(pick_common)}")
    print(f"\n→ 想换组合：nv trope list {genre} 自选；定了就 nv new 生成开书文件。")
    print("→ 结构：nv structure show 黄金三章 / 长篇卷结构 / 爽文节奏")


def structures():
    if not os.path.isdir(STRUCT):
        return []
    return sorted(f[:-3] for f in os.listdir(STRUCT) if f.endswith(".md"))


def structure_list():
    items = structures()
    if not items:
        print("（工具/structures/ 为空）"); return
    print("# 结构模板\n")
    for s in items:
        first = ""
        for l in open(os.path.join(STRUCT, f"{s}.md"), encoding="utf-8"):
            if l.strip() and not l.startswith("#") and not l.startswith(">"):
                first = l.strip(); break
        print(f"- **{s}**　{first[:60]}")
    print("\n看详情：nv structure show <名>")


def structure_show(name):
    for s in structures():
        if name == s or name in s:
            print(open(os.path.join(STRUCT, f"{s}.md"), encoding="utf-8").read()); return
    print(f"未找到结构模板「{name}」。现有：{structures()}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    tl = sub.add_parser("list"); tl.add_argument("genre", nargs="?", default=None)
    ts = sub.add_parser("show"); ts.add_argument("name"); ts.add_argument("genre", nargs="?", default=None)
    tp = sub.add_parser("pick"); tp.add_argument("genre", nargs="?", default=None); tp.add_argument("--n", type=int, default=3)
    sl = sub.add_parser("structure-list")
    ss = sub.add_parser("structure-show"); ss.add_argument("name")
    a = ap.parse_args()
    if a.cmd == "list": trope_list(a.genre)
    elif a.cmd == "show": trope_show(a.name, a.genre)
    elif a.cmd == "pick": trope_pick(a.genre, a.n)
    elif a.cmd == "structure-list": structure_list()
    elif a.cmd == "structure-show": structure_show(a.name)


if __name__ == "__main__":
    main()

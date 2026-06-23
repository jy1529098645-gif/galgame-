# -*- coding: utf-8 -*-
"""
起名器 (namegen.py) —— `nv name`，给书名/角色名/地名势力名一批候选供挑选
==========================================================================
按【当前(或指定)题材的语域/禁词】生成贴合题材的候选，避免出戏(西幻别中式名、玄幻别现代名…)。
开新书或加角色时，多给几个让用户选。

子命令：
  title  [--genre G] [--premise "一句话"] [--tone 基调] [--n 12]
         书名候选(多风格：大气/悬念/直白爽点式/文艺)，附一句卖点。
  char   [--genre G] [--gender 男|女|不限] [--role 主角|反派|配角|群像] [--surname 姓] [--n 15]
         角色名候选，每个附气质/适配定位一句。
  place  [--genre G] [--kind 地点|势力|组织] [--n 12]
         地名/势力名/组织名候选。

用法：
  uv run --with openai 工具/namegen.py title --genre 东方玄幻 --premise "废柴药童以医入道" --n 12
  uv run --with openai 工具/namegen.py char --genre 西方奇幻 --gender 女 --role 反派 --n 15
"""
import argparse, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib, genre  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

SYS = ("你是网文起名高手。**严格贴合给定题材的语域与禁词**(西幻用音译/西式名、东方玄幻用古意/仙气名、"
       "末日/都市用现代名或代号…绝不混用出戏)。名字要好记、不拗口、不烂俗、不雷同。只按要求列候选，"
       "每条一行：`名字 —— 一句注解`，不要多余解释、不要代码块。")


def _genre_block(g):
    gname, gtext = genre.load_preset(g)
    g = gname or g or "（未指定题材）"
    blk = f"【题材】{g}"
    if gtext:
        # 取语域/禁词相关段，控长度
        blk += "\n【题材语域/禁词(必须贴合，别用会出戏的他题材词)】\n" + gtext[:1800]
    return g, blk


def _run(sysp, user, n):
    cfg = nvlib.load_keys()
    cl, mdl = nvlib.client_for(cfg, nvlib.conf("models", "writer", "deepseek"))
    out = nvlib.chat(cl, mdl, sysp, user, temperature=0.95)
    if not out or out.startswith("__ERROR__"):
        print(f"生成失败：{out}"); return
    print(out.strip())
    print(f"\n→ 挑一个用：开书 `nv new --title <书名> …`；加角色写进 设定/人物.md。再来一批改 --n 或重跑。")


def cmd_title(args):
    g, blk = _genre_block(args.genre)
    formulas = ""
    fp = os.path.join(HERE, "tropes", "通用.md")
    if os.path.exists(fp):
        t = open(fp, encoding="utf-8").read()
        if "标题公式" in t:
            formulas = "\n【可参考的标题公式】\n" + t.split("标题公式", 1)[1][:600]
    extra = (f"\n【一句话设定】{args.premise}" if args.premise else "") + (f"\n【基调】{args.tone}" if args.tone else "")
    print(f"# 书名候选 · {g}（{args.n} 个）\n")
    _run(SYS, f"{blk}{extra}{formulas}\n\n给 {args.n} 个**风格各异**的书名(大气史诗/悬念钩子/直白爽点/文艺隐喻都来几个)，"
         "每个 `《书名》 —— 卖点一句`。贴题材、好记、不烂大街。", args.n)


def cmd_char(args):
    g, blk = _genre_block(args.genre)
    bits = []
    if args.gender and args.gender != "不限":
        bits.append(f"性别：{args.gender}")
    if args.role:
        bits.append(f"定位：{args.role}")
    if args.surname:
        bits.append(f"指定姓氏：{args.surname}")
    spec = ("；".join(bits)) or "不限"
    print(f"# 角色名候选 · {g}（{args.n} 个）　[{spec}]\n")
    _run(SYS, f"{blk}\n【要求】{spec}\n\n给 {args.n} 个贴题材的角色名，每个 `名字 —— 气质/适配定位一句`。"
         "名要符合该世界命名习惯(如西幻音译、玄幻古意/可用复姓)，男女分明、不雷同、不拗口、不烂俗。", args.n)


def cmd_place(args):
    g, blk = _genre_block(args.genre)
    print(f"# {args.kind}名候选 · {g}（{args.n} 个）\n")
    _run(SYS, f"{blk}\n\n给 {args.n} 个贴题材的【{args.kind}】名，每个 `名字 —— 一句定位/风貌`。"
         "符合该世界语域(西幻别中式、玄幻别现代)，有辨识度、可作剧情舞台。", args.n)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("title"); t.add_argument("--genre", default=""); t.add_argument("--premise", default="")
    t.add_argument("--tone", default=""); t.add_argument("--n", type=int, default=12)
    c = sub.add_parser("char"); c.add_argument("--genre", default=""); c.add_argument("--gender", default="")
    c.add_argument("--role", default=""); c.add_argument("--surname", default=""); c.add_argument("--n", type=int, default=15)
    p = sub.add_parser("place"); p.add_argument("--genre", default=""); p.add_argument("--kind", default="地点")
    p.add_argument("--n", type=int, default=12)
    a = ap.parse_args()
    if a.cmd == "title": cmd_title(a)
    elif a.cmd == "char": cmd_char(a)
    elif a.cmd == "place": cmd_place(a)


if __name__ == "__main__":
    main()

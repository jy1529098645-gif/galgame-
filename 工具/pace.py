# -*- coding: utf-8 -*-
"""
节奏与钩子 (pace.py) —— `nv pace`，治"太平、太均匀"
====================================================
长篇最怕**情节均匀**：每章一样长、一样平、一样推一小步，读起来没有起伏。
本模块把"松弛有度"变成写前可看、写后可查的**节奏卡 + 节拍器**：

  · 详略有度：每章先定【戏份】= 重场 / 常规 / 日常，给不同的【目标字数】与【详略写法】。
    重头戏慢下来精写，日常戏快进快出点到为止——别均匀铺满。
  · 小钩子（每章必做）：每章结尾留一个钩子衔接下一章。
  · 大钩子（每 10-20 章一个）：每隔一段必须有一个**推动主线的大转折**，否则剧情趋平。

戏份判定优先序：① 已成稿章 frontmatter 的『戏份』② 大纲/节奏与卷规划.md 的章次规划表
③ 启发式（落在大钩子窗口 → 建议重场；否则常规）。
大钩子节拍：扫全书 frontmatter 的『大钩子』字段，算距上一个大钩子多少章、是否进窗口/逾期。
节拍参数在 config.toml [pace]（big_hook_min/max + 各戏份字数带），可按书/题材调。

子命令：
  card <N>   节奏卡：本章戏份/目标字数/详略指引/小钩子提醒/大钩子节拍（写前看）
  map        全书节奏图谱：逐章戏份+钩子标记 + "是否太平"诊断（戏份分布/最大无大钩子跨度）

用法：
  uv run 工具/pace.py card 83
  uv run 工具/pace.py map
"""
import argparse, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import validate, nvlib  # noqa: E402  复用 chapter_files/parse_frontmatter/big_hook_history

ROOT = nvlib.project()
PLAN = os.path.join(ROOT, "大纲", "节奏与卷规划.md")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# 三档戏份 → 写法指引（详略有度的核心）
WEIGHTS = {
    "重场": "关键转折/对决/真相揭示/情感爆发。慢下来精写：动作分解、感官细节、人物心理、"
            "留白与潜台词、可多视角；节奏要有起伏，篇幅给足，是全书的'扬'。",
    "常规": "正常推进：一个事件 + 一段关系变化。详略均衡，对话与心理并重，稳步往前。",
    "日常": "生活切片/过场/铺垫。轻写、快进快出、点到为止——别均匀铺满。服务于人物质感、"
            "世界细节与后文铺垫，是衬托重场的'抑'，不要喧宾夺主。",
}
WEIGHT_ALIASES = {"过渡": "日常", "铺垫": "日常", "高潮": "重场", "大场": "重场", "正常": "常规"}
ORDER = ["重场", "常规", "日常"]


def hmin_hmax():
    hmin = int(nvlib.pconf("pace", "big_hook_min", 10) or 10)
    hmax = int(nvlib.pconf("pace", "big_hook_max", 20) or 20)
    return hmin, hmax


def words_band(weight):
    key = {"重场": "heavy_words", "常规": "normal_words", "日常": "light_words"}.get(weight, "normal_words")
    default = {"heavy_words": "3500-6000", "normal_words": "2500-3500", "light_words": "1500-2500"}[key]
    return nvlib.pconf("pace", key, default) or default


def norm_weight(w):
    w = (w or "").strip()
    return WEIGHT_ALIASES.get(w, w) if w in WEIGHT_ALIASES or w in WEIGHTS else (w or "")


def frontmatter_of(n):
    for nn, p, _ in validate.chapter_files():
        if nn == n:
            return validate.parse_frontmatter(open(p, encoding="utf-8").read())
    return None


def plan_weight(n):
    """从 大纲/节奏与卷规划.md 的章次规划表里查 N 的戏份。
    认任意 markdown 表格行，首格是章次(81)或区间(80-90)，次格 ∈ 重场/常规/日常/过渡…。"""
    if not os.path.exists(PLAN):
        return None
    for line in open(PLAN, encoding="utf-8"):
        if "|" not in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        rng = re.match(r"^0*(\d+)\s*(?:[-–~]\s*0*(\d+))?$", cells[0])
        if not rng:
            continue
        lo = int(rng.group(1)); hi = int(rng.group(2)) if rng.group(2) else lo
        w = norm_weight(cells[1])
        if w in WEIGHTS and lo <= n <= hi:
            return w
    return None


def weight_of(n):
    """返回 (戏份, 来源)。"""
    fm = frontmatter_of(n)
    if fm:
        w = norm_weight(fm.get("戏份", ""))
        if w in WEIGHTS:
            return w, "本章 frontmatter"
    w = plan_weight(n)
    if w:
        return w, "节奏与卷规划.md"
    # 启发：落在大钩子窗口（距上一个大钩子已 ≥ hmin 章）→ 该是重头戏了
    hmin, _ = hmin_hmax()
    bigs = validate.big_hook_history(at=n)
    last = max([c for c in bigs if c < n], default=0)
    if last and (n - last) >= hmin:
        return "重场", "启发(已进大钩子窗口)"
    return "常规", "默认(可在 frontmatter 或规划表里指定)"


def big_hook_status(n):
    """大钩子节拍器：返回人读的一行状态。"""
    hmin, hmax = hmin_hmax()
    bigs = validate.big_hook_history(at=n)
    prior = [c for c in bigs if c < n]
    self_big = n in bigs
    if not prior:
        base = (f"全书暂无已标注的大钩子（或本章是第一个）。从本章起，推动主线的章请在 "
                f"frontmatter 标 `大钩子: <一句>`；目标每 {hmin}-{hmax} 章一个。")
        if self_big:
            return "★ 本章已标为大钩子。" + base
        return base
    last = max(prior); gap = n - last
    tail = f"（上一个大钩子在第{last}章，距今 {gap} 章；窗口 {hmin}-{hmax}）"
    if self_big:
        return f"★ 本章标为大钩子，推动主线大转折。{tail}"
    if gap < hmin:
        return f"还早：{tail} → 本章按 {hmin}-{hmax} 节拍铺垫即可，先把小钩子做足。"
    if gap < hmax:
        return f"⚠ 已进窗口：{tail} → 本章/近几章宜推一个**大转折**（新威胁/真相/反转/格局变动）并标 `大钩子:`。"
    return f"🔴 大钩子逾期：{tail} → 剧情已趋平，**本章必须**推一个推动主线的大钩子并标 `大钩子:`。"


def card_text(n):
    weight, src = weight_of(n)
    band = words_band(weight)
    lines = [f"【节奏卡 · 第{n}章】",
             f"· 戏份：{weight}（来源：{src}）　目标字数：{band}",
             f"· 详略指引：{WEIGHTS.get(weight, WEIGHTS['常规'])}",
             "· 小钩子（每章必做）：结尾留一个钩子接下一章——抛个新威胁/疑点/承诺/反转之一，别平收。",
             f"· 大钩子节拍：{big_hook_status(n)}",
             "· 写后请在 frontmatter 标：戏份 / 章尾钩子 /（若推动主线）大钩子 —— 供 nv validate 与 nv pace map 对账。"]
    return "\n".join(lines)


def cmd_map():
    hmin, hmax = hmin_hmax()
    files = validate.chapter_files()
    if not files:
        print("章节/ 下还没有章节。"); return
    now = files[-1][0]
    dist = {"重场": 0, "常规": 0, "日常": 0, "未标": 0}
    no_hook = []
    bigs = []
    rows = []
    for n, p, _ in files:
        fm = validate.parse_frontmatter(open(p, encoding="utf-8").read())
        w = norm_weight(fm.get("戏份", ""))
        hook = (fm.get("章尾钩子") or "").strip()
        big = (fm.get("大钩子") or "").strip()
        big_on = bool(big) and big not in ("无", "—", "-", "/", "空")
        if big_on:
            bigs.append(n)
        if w not in WEIGHTS:
            dist["未标"] += 1; w_disp = "·"
        else:
            dist[w] += 1; w_disp = w
        if not hook or hook in ("无", "—", "-"):
            no_hook.append(n)
            hk_disp = " "
        else:
            hk_disp = "钩"
        rows.append((n, w_disp, hk_disp, "★" if big_on else ""))

    print(f"# 节奏图谱 · 截至第{now}章　(节拍目标：小钩子每章 / 大钩子每 {hmin}-{hmax} 章)\n")
    # 紧凑逐章一行
    for n, w, hk, b in rows:
        print(f"  第{n:>3}章  戏份:{w:<2} 小钩子:{hk} {b}")
    print()
    print("— 诊断 —")
    tot = len(files)
    print(f"· 戏份分布：重场 {dist['重场']} ｜ 常规 {dist['常规']} ｜ 日常 {dist['日常']} ｜ 未标 {dist['未标']}（共 {tot} 章）")
    heavy_ratio = dist["重场"] / tot if tot else 0
    if dist["未标"] > tot * 0.5:
        print("  ⚠ 过半章节未标戏份，无法判断详略是否有度——成稿请在 frontmatter 标『戏份』。")
    elif dist["重场"] == 0:
        print("  🔴 全程没有重场：情节太平。挑关键转折章定为『重场』精写，制造起伏。")
    elif heavy_ratio > 0.45:
        print("  ⚠ 重场占比偏高：连续高潮易疲劳，穿插『日常』做'抑'，张弛才有度。")
    print(f"· 未标章尾钩子：{len(no_hook)} 章" + (f"（如 {no_hook[:12]}…）" if no_hook else "　✅"))
    # 大钩子最大跨度
    spans = []
    last = 0
    for m in bigs:
        spans.append((last, m)); last = m
    spans.append((last, now))
    worst = max(((b - a, a, b) for a, b in spans), default=(0, 0, 0))
    print(f"· 已标大钩子：{len(bigs)} 个" + (f"（第 {bigs} 章）" if bigs else "（无）"))
    if worst[0] > hmax:
        a, b = worst[1], worst[2]
        print(f"  🔴 最长 {worst[0]} 章无大钩子（第{a+1 if a else 1}-{b}章 > 上限 {hmax}）：剧情趋平，安排一个大转折。")
    elif bigs:
        print(f"  ✅ 最长无大钩子跨度 {worst[0]} 章，在 {hmax} 以内。")
    elif tot >= hmax:
        print(f"  🔴 全书无大钩子：每 {hmin}-{hmax} 章应有一个推动主线的大转折。")
    print("\n→ 写前看本章节奏卡：nv pace card <N>；硬性节拍校验：nv validate --at <N>（pace 维度）。")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    pc = sub.add_parser("card"); pc.add_argument("chapter", type=int)
    sub.add_parser("map")
    a = ap.parse_args()
    if a.cmd == "card":
        print(card_text(a.chapter))
    elif a.cmd == "map":
        cmd_map()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()

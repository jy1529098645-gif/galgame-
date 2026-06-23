# -*- coding: utf-8 -*-
"""
repcheck.py —— 全书"自我重复 / AI-tic"检测器（无LLM·项目感知·自动发现）
================================================================
单章看不出、合起来才现形的通病：同一个体征/意象/收尾被几十章反复用。
本工具**自动发现**全书高频的口头禅/母题（不靠手填词表，换本书也能用），并查：

  ① 自动发现·高频意象/口头禅   按"出现章数(覆盖率) × 每千字密度"排序，过半覆盖=过度依赖
  ② 体征/微动作 tic 密度        通用身体-动作词（后颈/喉结/瞳孔/攥/顿…）每章次数，>1.2/章=过载
  ③ 章尾收法同质化              统计章尾落在哪类 beat（某意象/对白/"没X"式留白），聚堆=套路化
  ④ 跨章撞句                    ≥2 章里近乎重复的长句/比喻（并发生成最易撞）

与 validate(账本法) / audit(单章文学) 互补：这把尺子专量"全书尺度的重复"。
项目感知：跟随 nv use / NV_PROJECT 的活动项目，自动排除该书人物/势力名（出现多本属正常）。

用法：
  nv repcheck                 # 全书
  nv repcheck 4 50            # 第4-50章
  nv repcheck --top 30        # 多看几个候选
"""
import argparse, os, re, sys, glob, sqlite3
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

CJK = "一-鿿"

# 功能词/通用搭配 stoplist（避免把"一个/没有/起来"当口头禅）。只需覆盖最常见的虚词搭配。
STOP_NG = set("""
一个 没有 自己 这个 那个 什么 一下 一样 起来 知道 已经 还是 可能 这样 那样 的人 的话 一声 一阵
似的 只是 不是 就是 还有 一点 两个 三个 这时 此刻 出来 过来 过去 进来 下来 上来 一直 不再 不会
不能 没人 有人 像是 仿佛 忽然 终于 然后 现在 刚才 一种 一边 一把 一只 第一 这才 这是 那是 也不
都不 没什么 不动 这种 那种 之前 之后 里头 外头 那边 这边 一条 一道 一团 半天 半晌 这么 那么
他们 她们 它们 我们 你们 自己的 他的 她的 你的 我的 它的 没有人 所有 一切 每个 每一 之间 当中
了一 了一下 来的 的东 的那 的手 他没 像在 个人 下去 在他 着那 沉的 沉没 一次 这一 那一 有点 有些
一只手 一句话 一点点 看了 看着 转过 抬起 低下 伸出 一下子 没有再 像是在 不知道 看不见 听不见
""".split())

# 纯语法/虚词字：若一个 2gram 含这类字，多半是语法碎片而非"意象/口头禅"，从①里滤掉。
FUNCTION_CHARS = set("的了着地得之在他她它你我这那个来去没要就都也还又被把与和所对从向往上下里外边")

GENERIC_TIC = ["后颈", "后背", "脊背", "喉结", "喉咙", "瞳孔", "指节", "心口", "太阳穴", "眉头", "眉心",
               "嘴角", "牙关", "鼻尖", "胸口", "拳头",
               "攥", "顿了顿", "顿住", "抿", "咽", "皱", "眯", "深吸", "倒吸", "咬牙", "捏白", "滚动"]


def body_of(text):
    parts = text.split("---", 2)
    return parts[2] if len(parts) >= 3 else text


def list_files(lo=1, hi=9999):
    """活动项目 章节/ 下 [lo,hi] 区间的 (章次, 路径)，按章次排序。"""
    chap_dir = nvlib.ppath("章节")
    files = []
    for p in sorted(glob.glob(os.path.join(chap_dir, "第0*.md"))):
        b = os.path.basename(p)
        if "_v1" in b or "_old" in b:
            continue
        m = re.search(r"第\s*0*(\d+)\s*章", b)
        if not m:
            continue
        n = int(m.group(1))
        if lo <= n <= hi:
            files.append((n, p))
    files.sort()
    return files


def cjk_segments(s):
    """切成纯中文片段（按任何非中文字符断开，避免 n-gram 跨标点/跨句）。"""
    return re.findall(f"[{CJK}]+", s)


def char_count(s):
    return len(re.findall(f"[{CJK}]", s))


def load_entity_names():
    """从活动项目 kg.db 读人物/势力名（含别名），用于把它们从口头禅候选里剔除。"""
    names = set()
    db = nvlib.state("kg.db")
    if os.path.exists(db):
        try:
            c = sqlite3.connect(db)
            for row in c.execute("SELECT name, aliases FROM entities"):
                nm = row[0] or ""
                base = re.sub(r"[（(].*?[)）]", "", nm).strip()
                for x in (nm, base):
                    if x:
                        names.add(x)
                if row[1]:
                    for a in re.split(r"[、,，]", row[1]):
                        a = a.strip()
                        if a:
                            names.add(a)
            c.close()
        except Exception:
            pass
    return names


def make_name_masker(names):
    """返回一个函数：把正文里的人物/势力名替换成空格，避免人名碎片(如"陆沉"→"沉的")污染 n-gram。"""
    longs = sorted([n for n in names if len(n) >= 2], key=len, reverse=True)
    if not longs:
        return lambda s: s
    rx = re.compile("|".join(re.escape(x) for x in longs))
    return lambda s: rx.sub(" ", s)


def collect(files, mask=None):
    """逐章统计 2-4gram：返回 {gram: [出现章数, 总次数]} 与每章中文字数。mask=掩人名函数。"""
    mask = mask or (lambda s: s)
    gram_chaps = Counter()   # 出现在多少章
    gram_total = Counter()   # 总次数
    chap_chars = {}
    for n, path in files:
        raw = body_of(open(path, encoding="utf-8").read())
        chap_chars[n] = char_count(raw)
        body = mask(raw)
        seen_here = set()
        local = Counter()
        for seg in cjk_segments(body):
            L = len(seg)
            for size in (2, 3, 4):
                for i in range(0, L - size + 1):
                    g = seg[i:i + size]
                    local[g] += 1
        for g, c in local.items():
            gram_total[g] += c
            if g not in seen_here:
                gram_chaps[g] += 1
                seen_here.add(g)
    return gram_chaps, gram_total, chap_chars


def dedup_substrings(cands):
    """若短 gram 的次数≈某个更长 gram（短是长的子串且次数相近），保留长的（更具体）。
    cands: list of (gram, chaps, total) 已按显著度排序。"""
    kept = []
    for g, ch, tot in cands:
        drop = False
        for kg, kch, ktot in kept:
            if g in kg and tot <= ktot * 1.25:   # g 是已保留长串的子串、次数没明显更多
                drop = True
                break
        if not drop:
            kept.append((g, ch, tot))
    return kept


def discover(gram_chaps, gram_total, chap_chars, ntotal, exclude, top):
    total_chars = sum(chap_chars.values()) or 1
    cands = []
    for g, ch in gram_chaps.items():
        tot = gram_total[g]
        if g in STOP_NG:
            continue
        # 2gram 含纯语法字 → 语法碎片，滤掉（后颈/喉结/瞳孔/灰白等意象不含这些字，不受影响）
        if len(g) == 2 and any(c in FUNCTION_CHARS for c in g):
            continue
        # ≥3gram 以语法字开头/结尾 → 多半是"的东西/出来的/他知道"式碎片（真母题如"脚跟先着地"以实词开头，不受影响）
        if len(g) >= 3 and (g[0] in FUNCTION_CHARS or g[-1] in FUNCTION_CHARS):
            continue
        if g in exclude or any(g in e or e in g for e in exclude if len(e) >= 2):
            continue
        # 噪声门槛：覆盖≥25%章 且 总次数≥章数（平均每章≥1）才算候选
        if ch < max(2, ntotal * 0.25):
            continue
        if tot < ntotal:
            continue
        cands.append((g, ch, tot))
    # 显著度：先按覆盖章数，再按总次数
    cands.sort(key=lambda x: (x[1], x[2]), reverse=True)
    cands = dedup_substrings(cands)
    return cands[:top], total_chars


def fmt_bar(pct, width=24):
    return "█" * min(width, int(round(pct / 100 * width)))


# ---------- 预防式去重：给写作上下文用的"避用清单"（可被 context.py 调用） ----------
def crutch_budget(lo=1, hi=9999):
    """返回截至 [lo,hi] 章的超用情况：{tics:[(词,每章次,覆盖%)], tail:(词,占比%)|None, ntotal}。
    供"预防式去重"——写下一章前就知道哪些体征/收法已被用滥，主动避开。"""
    files = list_files(lo, hi)
    ntotal = len(files)
    if ntotal < 3:
        return {"tics": [], "tail": None, "ntotal": ntotal}
    bodies = {n: body_of(open(p, encoding="utf-8").read()) for n, p in files}
    tics = []
    for w in GENERIC_TIC:
        tot = sum(b.count(w) for b in bodies.values())
        per = tot / ntotal
        if per >= 1.0:                       # 平均每章≥1次=已偏多
            chs = sum(1 for b in bodies.values() if w in b)
            tics.append((w, round(per, 1), chs * 100 // ntotal))
    tics.sort(key=lambda x: -x[1])
    tail_words = Counter()
    for n, p in files:
        body = body_of(open(p, encoding="utf-8").read()).strip()
        cj = re.findall(f"[{CJK}]", body)
        tail = "".join(cj[-90:])
        for w in GENERIC_TIC:
            if w in tail:
                tail_words[w] += 1
    tail = None
    if tail_words:
        w, c = tail_words.most_common(1)[0]
        if c * 100 // ntotal >= 30:
            tail = (w, c * 100 // ntotal)
    return {"tics": tics[:10], "tail": tail, "ntotal": ntotal}


def budget_text(upto=None):
    """写作上下文注入用：截至 (upto-1) 章已超用的体征/收法 → 本章避用清单。无打印，返回字符串。"""
    hi = (upto - 1) if upto else 9999
    b = crutch_budget(1, hi)
    if b["ntotal"] < 3 or (not b["tics"] and not b["tail"]):
        return ""
    lines = [f"## ⚠ 全书去重·避用清单（截至第{hi}章已超用，本章换体征/留白，别复读）"]
    for w, per, pct in b["tics"][:8]:
        lines.append(f"- 「{w}」已 {per}/章、覆盖 {pct}%——本章尽量换一种体征/写法")
    if b["tail"]:
        w, pct = b["tail"]
        lines.append(f"- ⚠ 已有 {pct}% 的章尾落在「{w}」上——**本章换一个收法**（环境/对白/动作/他人反应/留白）")
    lines.append("（来自 nv repcheck·无模型成本。预防式去重：写时避开胜过事后改。）")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lo", nargs="?", type=int, default=1)
    ap.add_argument("hi", nargs="?", type=int, default=9999)
    ap.add_argument("--top", type=int, default=24)
    ap.add_argument("--tail", type=int, default=90, help="章尾取多少中文字做收法分析")
    args = ap.parse_args()

    files = list_files(args.lo, args.hi)
    ntotal = len(files)
    if ntotal == 0:
        sys.exit(f"未找到章节：{nvlib.ppath('章节')}（第{args.lo}-{args.hi}章）。先 nv use 切到本书。")

    print(f"=== 全书重复检测（无LLM）·第{files[0][0]}-{files[-1][0]}章，共 {ntotal} 章 · 项目 {nvlib.project()} ===\n")

    exclude = load_entity_names()
    masker = make_name_masker(exclude)
    gram_chaps, gram_total, chap_chars = collect(files, masker)
    total_chars = sum(chap_chars.values()) or 1

    # ① 自动发现
    cands, _ = discover(gram_chaps, gram_total, chap_chars, ntotal, exclude, args.top)
    print("【① 自动发现·高频意象/口头禅】(覆盖过半=过度依赖；密度=每千中文字次数)")
    print(f"  {'词':<10}{'覆盖章':>7}{'总次':>7}{'密度':>7}   提示")
    for g, ch, tot in cands:
        pct = ch * 100 // ntotal
        dens = tot / total_chars * 1000
        flag = "  ⚠覆盖过半" if pct >= 50 else ("  ·偏高" if pct >= 35 else "")
        if dens >= 1.5:
            flag += "  ⚠密度过载"
        print(f"  {g:<10}{ch:>5}/{ntotal:<2}{tot:>7}{dens:>7.2f}{flag}")
    print("  → ⚠项在精修/续写时压降：重场景重击、平时换体征/留白，别章章复读。\n")

    # ② 通用体征/微动作 tic 密度
    print("【② 体征/微动作 tic 密度】(均>1.2/章=过载，需变体替换)")
    bodies = {n: body_of(open(p, encoding="utf-8").read()) for n, p in files}
    for w in GENERIC_TIC:
        tot = sum(b.count(w) for b in bodies.values())
        if tot == 0:
            continue
        chs = sum(1 for b in bodies.values() if w in b)
        per = tot / ntotal
        flag = "  ⚠过载" if per > 1.2 else ""
        if tot:
            print(f"  {w:<8}{tot:>5}次  {per:>4.1f}/章  覆盖{chs:>3}/{ntotal}{flag}")
    print()

    # ③ 章尾收法同质化
    print(f"【③ 章尾收法同质化】(章尾{args.tail}字)")
    tail_grams = Counter()
    no_x = 0
    tail_words = Counter()
    for n, p in files:
        body = body_of(open(p, encoding="utf-8").read()).strip()
        cj = re.findall(f"[{CJK}]", body)
        tail = "".join(cj[-args.tail:])
        if re.search(r"没(说|动|出声|应|回头|再|出息|接话|吭声)", tail):
            no_x += 1
        for w in GENERIC_TIC + [g for g, _, _ in cands[:12]]:
            if w in tail:
                tail_words[w] += 1
    print(f"  '没X'式克制留白收尾：{no_x}/{ntotal} 章"
          + ("  ⚠成套路" if no_x * 100 // ntotal >= 25 else ""))
    common_tail = [(w, c) for w, c in tail_words.most_common(8) if c >= max(2, ntotal * 0.15)]
    if common_tail:
        print("  章尾高频落点（聚堆=同一个收法）：")
        for w, c in common_tail:
            pct = c * 100 // ntotal
            print(f"    {w:<8}{c:>3}/{ntotal} 章 ({pct}%)" + ("  ⚠" if pct >= 30 else ""))
    print()

    # ④ 跨章撞句（长 n-gram 在 ≥2 章重复）
    print("【④ 跨章撞句】(≥8字片段在多章近乎重复出现)")
    long_chaps = Counter(); long_total = Counter(); long_where = {}
    for n, p in files:
        body = masker(body_of(open(p, encoding="utf-8").read()))
        seen = set()
        for seg in cjk_segments(body):
            L = len(seg)
            for i in range(0, L - 8 + 1):
                g = seg[i:i + 8]
                long_total[g] += 1
                if g not in seen:
                    long_chaps[g] += 1; seen.add(g)
                    long_where.setdefault(g, []).append(n)
    hits = [(g, long_chaps[g], long_where[g]) for g in long_chaps
            if long_chaps[g] >= 2 and g not in STOP_NG]
    hits = [h for h in hits if not any(e in h[0] for e in exclude if len(e) >= 3)]
    hits.sort(key=lambda x: x[1], reverse=True)
    hits = dedup_substrings([(g, ch, ch) for g, ch, _ in hits])
    shown = 0
    for g, ch, _ in hits:
        if shown >= 12:
            break
        where = long_where.get(g, [])
        print(f"  「{g}」 出现在 {ch} 章：{where[:8]}")
        shown += 1
    if shown == 0:
        print("  （未发现≥8字的明显撞句）")
    print("\n— 提示：①④的⚠项 = 全书去重工单；可据此做受控变体改写。无模型成本，可随时复跑。")


if __name__ == "__main__":
    main()

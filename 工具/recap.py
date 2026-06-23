# -*- coding: utf-8 -*-
"""
角色重现回顾 (recap.py) —— `nv recap <角色> [--at N]`
======================================================
久未出场的角色再登场前，一屏回顾"他是谁、什么内核、当下什么状态、跟谁什么关系、
欠着什么/藏着什么、上次交互发生了什么、相关伏笔有哪些"——避免重现走形。
无 LLM，全部从账本/图谱切片。

用法： uv run 工具/recap.py 苏璃 --at 82   （= bash 工具/nv recap 苏璃 --at 82）
"""
import argparse, glob, os, re, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib, ledger, interact  # noqa: E402
ROOT = nvlib.project()
KG_DB = nvlib.state("kg.db")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def relations_at(name, at, limit=8):
    if not os.path.exists(KG_DB):
        return []
    c = sqlite3.connect(KG_DB)
    nm = ledger.kg_resolve(name)
    out = []
    for src, dst, typ, st, note, cs, ce in c.execute(
            "SELECT src,dst,type,strength,note,chapter_start,chapter_end FROM relations "
            "WHERE src=? OR dst=?", (nm, nm)):
        if at is not None and not (cs <= at <= ce):
            continue
        other = dst if src == nm else src
        out.append((other, typ, st, note, cs, ce))
    c.close()
    # 按 |强度| 排，取最相关的
    out.sort(key=lambda r: abs(r[2] or 0), reverse=True)
    # 同一 other 去重保最强
    seen, uniq = set(), []
    for r in out:
        if r[0] in seen:
            continue
        seen.add(r[0]); uniq.append(r)
    return uniq[:limit]


def recent_interactions(name, at, limit=6):
    nm = ledger.kg_resolve(name)
    rows = []
    for r in interact._log_rows():
        if len(r) < 4:
            continue
        if nm not in (ledger.kg_resolve(r[1]), ledger.kg_resolve(r[2])):
            continue
        ch = ledger.chap_num(r[0])
        if at is not None and (ch or 0) > at:
            continue
        rows.append((ch or 0, r))
    rows.sort(key=lambda x: x[0])
    return [r for _, r in rows[-limit:]]


def last_appearance(name, at):
    nm = ledger.kg_resolve(name)
    last = None
    for nn, p, _ in __import__("validate").chapter_files():
        if at is not None and nn > at:
            continue
        fm = __import__("validate").parse_frontmatter(open(p, encoding="utf-8").read())
        chars = [x for x in re.split(r"[,，、]", fm.get("出场人物", "").strip("[] ")) if x.strip()]
        if any(ledger.kg_resolve(x.strip()) == nm or x.strip() == name for x in chars):
            last = (nn, fm.get("标题", ""))
    return last


def clip(s, n=170):
    s = re.sub(r"\s+", " ", (s or "").strip())
    return s if len(s) <= n else s[:n] + "…"


def recap(name, at):
    nm = ledger.kg_resolve(name)
    pa = interact.persona(name)
    tag = f"（截至第{at}章）" if at else ""
    print(f"# 角色回顾 · {nm}{tag}\n> 重现前过一遍，防走形。\n")

    print("## 身份 · 内核")
    if pa.get("look"):
        print(f"- 外貌：{clip(pa['look'])}")
    for label, key in (("声口", "voice"), ("公开人设", "facade"), ("真实内核", "core"),
                       ("善恶错位", "moral"), ("自我逻辑", "selflogic"), ("隐藏目标", "hidden"),
                       ("底线", "limit"), ("行为逻辑", "logic"), ("当前目标", "goal"), ("背景", "bg")):
        if pa.get(key):
            print(f"- {label}：{clip(pa[key])}")
    if not any(pa.values()):
        print("- （设定/人物.md 无此角色卡或无字段；可 nv expand 内核 补深度）")

    print("\n## 当下状态切片（最近）")
    s = ledger.find_entity(ledger.load_entities(), name)
    if s:
        body = ledger.slice_body(s["body"], at, keep=3)
        bullets = [l for l in body.splitlines() if l.strip().startswith("-")]
        tail = bullets[-3:] if bullets else [l for l in body.splitlines() if l.strip()][-3:]
        if tail:
            for l in tail:
                print("- " + clip(l.lstrip("- ").strip(), 200))
        else:
            print("（账本无近期状态）")
    else:
        print("（实体账本暂无此角色，建议建 追踪/实体/<名>.md）")

    print("\n## 关系（当前有效·按亲疏/敌友强度）")
    rels = relations_at(name, at)
    if rels:
        for other, typ, st, note, cs, ce in rels:
            lvl = interact.tier_of(st)[0]
            span = "" if (cs == 0 and ce == 9999) else f"[ch{cs}-{'∞' if ce==9999 else ce}]"
            print(f"- {nm} —[{typ},{st:+d}·{lvl}]{span}→ {other}　{clip(note, 50)}")
    else:
        print("（kg 暂无其关系；nv kg build 或 rel-set）")

    print("\n## 最近交互（防走形）")
    ints = recent_interactions(name, at)
    if ints:
        for r in ints:
            lo = r[4] if len(r) > 4 else ""
            print(f"- 第{ledger.chap_num(r[0])}章 与 {r[2] if ledger.kg_resolve(r[1])==nm else r[1]}：{clip(r[3], 90)}"
                  + (f"（遗留：{clip(lo, 50)}）" if lo and lo not in ('-', '—', '无') else ""))
    else:
        print("（交互记录账本无相关条目；写后 nv apply --accept interaction 累积）")

    print("\n## 相关·未收伏笔")
    fr = ledger.foreshadow_rows([name], at)
    rel_fr = [(r, why) for r, why in fr if name in (r[1] + r[5]) or "相关" in why]
    if rel_fr:
        for r, why in rel_fr[:8]:
            print(f"- [{r[0]}] {r[1][:60]}…（{why}）")
    else:
        print("（无明显相关未收伏笔）")

    la = last_appearance(name, at)
    print(f"\n## 上次出场：" + (f"第{la[0]}章《{la[1]}》" if la else "（未在已写章节的出场人物中找到）"))
    print("\n→ 据此保持其内核/关系/口径一致；写对手戏可 nv interact card；写后用 nv archive 抽 interactions 续记。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--at", type=int, default=None)
    a = ap.parse_args()
    recap(a.name, a.at)


if __name__ == "__main__":
    main()

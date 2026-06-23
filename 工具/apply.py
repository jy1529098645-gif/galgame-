# -*- coding: utf-8 -*-
"""
回写闭环 (apply.py) —— 把"状态变更提案"经作者确认后写入账本
==========================================================
闭合工具链最大的断点：`nv archive` 抽出的 章节工作区/NNN/extracted_state.json 一直靠
人工回写。本模块提供可审批事务：

  diff   <N>                          看本章状态变更提案（人读）
  apply  <N> [--accept 类,...] [--force] [--reject-item ID]
         把提案按类写进 追踪/ 账本（默认全类）。写前自动备份，且对已存在行去重。
  reject <N> --item <ID>              把某条记入 decisions.json，apply 时跳过

类别(--accept)：memory(忘却清单) / foreshadow(伏笔与回收) / event(事件影响)
              / timeline(时间线与季节) / entity(实体分片)

铁律：**AI 永远只提案；只有 apply 这个确认动作才写 Canon。** 写入行统一打 `(Derived 待核)`
标记，便于事后复核。决策落 章节工作区/NNN/decisions.json，可重入、不重复写。

用法：
  uv run 工具/apply.py diff 80
  uv run 工具/apply.py apply 80 --accept memory,timeline
  uv run 工具/apply.py reject 80 --item F003
"""
import argparse, glob, json, os, re, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ledger  # noqa: E402
import nvlib   # noqa: E402

ROOT = nvlib.project()
TRACK = os.path.join(ROOT, "追踪")
ENT_DIR = os.path.join(TRACK, "实体")
WORKSPACE = os.path.join(ROOT, "章节工作区")
BACKUP = os.path.join(TRACK, ".backup")

WANGQUE = os.path.join(TRACK, "忘却清单.md")
FORESHADOW = os.path.join(TRACK, "伏笔与回收.md")
EVENTS = os.path.join(TRACK, "事件影响.md")
TIMELINE = os.path.join(TRACK, "时间线与季节.md")

CATS = ["memory", "foreshadow", "event", "timeline", "entity", "relation", "interaction"]
TAG = "（Derived 待核）"
KG_DB = nvlib.state("kg.db")
INTERLOG = os.path.join(TRACK, "交互记录.md")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


# ---------- 基础 ----------
def load_json(n):
    p = os.path.join(WORKSPACE, f"{n:03d}", "extracted_state.json")
    if not os.path.exists(p):
        sys.exit(f"找不到 {p}　——先跑 nv archive 章节/第{n:03d}章-*.md")
    return json.load(open(p, encoding="utf-8"))


def decisions_path(n):
    return os.path.join(WORKSPACE, f"{n:03d}", "decisions.json")


def load_decisions(n):
    p = decisions_path(n)
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    return {"applied": {}, "rejected": []}


def save_decisions(n, d):
    json.dump(d, open(decisions_path(n), "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def backup(path):
    if not os.path.exists(path):
        return
    os.makedirs(BACKUP, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = os.path.join(BACKUP, f"{os.path.basename(path)}.{stamp}.bak")
    shutil.copy2(path, dst)


# ---------- 表格读写 ----------
def _split(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_sep(cells):
    return all(set(c) <= set("-: ") for c in cells)


def table_append(path, cells):
    """在最后一行表格行之后插入新行（保留表后散文，如忘却清单的『待修订对齐项』）。"""
    lines = open(path, encoding="utf-8").read().splitlines()
    last = -1
    for i, ln in enumerate(lines):
        if ln.strip().startswith("|"):
            last = i
    row = "| " + " | ".join(str(c).replace("|", "／").replace("\n", " ") for c in cells) + " |"
    if last < 0:
        lines.append(row)
    else:
        lines.insert(last + 1, row)
    backup(path)
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def table_rows_with_idx(path):
    """返回 [(行号, cells)]，只含数据行（跳过表头与分隔行）。"""
    lines = open(path, encoding="utf-8").read().splitlines()
    out, seen_sep = [], False
    for i, ln in enumerate(lines):
        if not ln.strip().startswith("|"):
            continue
        cells = _split(ln)
        if _is_sep(cells):
            seen_sep = True; continue
        if not seen_sep:
            continue
        out.append((i, cells))
    return lines, out


def table_set_cell(path, line_idx, col, value):
    lines = open(path, encoding="utf-8").read().splitlines()
    cells = _split(lines[line_idx])
    while len(cells) <= col:
        cells.append("")
    cells[col] = str(value).replace("|", "／")
    lines[line_idx] = "| " + " | ".join(cells) + " |"
    backup(path)
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def chapter_has_row(path, n, col=0):
    """该账本是否已有 第N章 的行（去重用）。"""
    _, rows = table_rows_with_idx(path)
    for _, cells in rows:
        if col < len(cells) and ledger.chap_num(cells[col]) == n:
            return True
    return False


# ---------- 各类回写 ----------
def apply_memory(n, data):
    mc = data.get("memory_cost") or {}
    if not any(mc.get(k) for k in ("force_used", "crack", "lost_memory", "level")):
        return "memory：提案为空，跳过"
    if chapter_has_row(WANGQUE, n):
        return f"memory：忘却清单已有第{n}章行，跳过（避免重复；如需改用手工）"
    note = mc.get("note", "")
    status = (f"{TAG} {note}" if note else TAG)
    table_append(WANGQUE, [f"{n:03d}", mc.get("force_used", ""), mc.get("crack", ""),
                           mc.get("lost_memory", ""), mc.get("level", ""), status])
    return f"memory：忘却清单 + 第{n}章行 ✅"


def apply_timeline(n, data):
    tl = data.get("timeline") or {}
    if not any(tl.values()):
        return "timeline：提案为空，跳过"
    if chapter_has_row(TIMELINE, n):
        return f"timeline：时间线已有第{n}章行，跳过"
    table_append(TIMELINE, [f"{n:03d}", tl.get("story_time", ""), tl.get("since_last", ""),
                            tl.get("key_event", ""), tl.get("duration", "")])
    return f"timeline：时间线 + 第{n}章行 ✅"


def apply_events(n, data):
    evs = data.get("event_effects") or []
    if not evs:
        return "event：提案为空，跳过"
    _, rows = table_rows_with_idx(EVENTS)
    existing = {cells[0] for _, cells in rows if cells}
    added = 0
    for e in evs:
        name = (e.get("event") or "").strip()
        if not name or name in existing:
            continue
        closed = "是" if e.get("closed") else "否"
        table_append(EVENTS, [name, f"{n:03d}", "", e.get("scope", ""),
                              e.get("ongoing", ""), closed])
        existing.add(name); added += 1
    return f"event：事件影响 +{added} 行 ✅" if added else "event：无新增（已存在）"


def apply_foreshadow(n, data):
    fs = data.get("foreshadowing") or []
    if not fs:
        return "foreshadow：提案为空，跳过"
    msgs = []
    for f in fs:
        fid = (f.get("id") or "").strip()
        action = f.get("action", "")
        detail = f.get("detail", "")
        lines, rows = table_rows_with_idx(FORESHADOW)
        match = next((idx for idx, cells in rows if cells and cells[0] == fid), None)
        if action == "埋":
            if not re.match(r"^F\d{2,}$", fid):           # 占位/新 → 自动编号
                nums = [int(c[0][1:]) for _, c in rows if re.match(r"^F\d+$", c[0])]
                fid = f"F{(max(nums)+1) if nums else 1:03d}"
            if any(cells and cells[0] == fid for _, cells in rows):
                msgs.append(f"  {fid} 已存在，跳过埋设")
            else:
                table_append(FORESHADOW, [fid, detail, f"ch{n}", "待定", "进行中", TAG])
                msgs.append(f"  + 埋 {fid} ✅")
        elif action in ("收", "回收"):
            if match is not None:
                table_set_cell(FORESHADOW, match, 4, "已收")   # 状态列
                msgs.append(f"  ~ {fid} 状态→已收 ✅")
            else:
                msgs.append(f"  ⚠ 收 {fid} 未在表中找到")
        else:  # 进展
            if match is not None:
                cells = _split(open(FORESHADOW, encoding="utf-8").read().splitlines()[match])
                old = cells[5] if len(cells) > 5 else ""
                table_set_cell(FORESHADOW, match, 5, f"{old}；[ch{n}]{detail[:30]}".lstrip("；"))
                msgs.append(f"  ~ {fid} 进展已记 ✅")
            else:
                msgs.append(f"  ⚠ 进展 {fid} 未找到")
    return "foreshadow：\n" + "\n".join(msgs)


def apply_entity(n, data):
    ecs = data.get("entity_changes") or []
    if not ecs:
        return "entity：提案为空，跳过"
    msgs, missing = [], []
    for ec in ecs:
        name = (ec.get("entity") or "").strip()
        change = (ec.get("change") or "").strip()
        if not name or not change:
            continue
        canon = ledger.kg_resolve(name)
        fp = os.path.join(ENT_DIR, ledger.safe_name(canon) + ".md")
        if not os.path.exists(fp):
            fp2 = os.path.join(ENT_DIR, ledger.safe_name(name) + ".md")
            fp = fp2 if os.path.exists(fp2) else fp
        if not os.path.exists(fp):
            missing.append(name); continue
        body = open(fp, encoding="utf-8").read()
        if change[:18] in body:
            msgs.append(f"  {name}: 疑似已记，跳过"); continue
        backup(fp)
        with open(fp, "a", encoding="utf-8") as fh:
            fh.write(f"\n- 第{n}章：{change}　{TAG}")
        msgs.append(f"  + {name} ✅")
    out = "entity：\n" + "\n".join(msgs) if msgs else "entity：无写入"
    if missing:
        out += f"\n  ⚠ 未建档实体（已跳过，请先建 追踪/实体/<名>.md）：{missing}"
    return out


def apply_relations(n, data):
    """关系演进按【时间态】写入 kg：旧关系截至 frm-1，新关系自 frm 起。人物↔人物/势力↔势力/人物↔势力通用。"""
    import sqlite3
    changes = data.get("relationship_changes") or []
    if not changes:
        return "relation：提案为空，跳过"
    if not os.path.exists(KG_DB):
        return "relation：kg.db 不存在，先 nv kg build --source 设定/"
    backup(KG_DB)
    c = sqlite3.connect(KG_DB)
    msgs = []
    for ch in changes:
        src = ledger.kg_resolve((ch.get("src") or "").strip())
        dst = ledger.kg_resolve((ch.get("dst") or "").strip())
        typ = (ch.get("new_type") or "").strip()
        if not src or not dst or not typ:
            continue
        try:
            st = int(ch.get("new_strength", 0))
        except Exception:
            st = 0
        frm = int(ch.get("from_chapter") or n)
        note = (ch.get("note") or "").strip() + f" {TAG}"
        if c.execute("SELECT 1 FROM relations WHERE src=? AND dst=? AND type=? AND chapter_start=?",
                     (src, dst, typ, frm)).fetchone():
            msgs.append(f"  {src}↔{dst}[{typ}] 自{frm} 已存在，跳过"); continue
        # 关闭该对(任一方向)跨越 frm 的旧关系：chapter_end 截到 frm-1
        c.execute("UPDATE relations SET chapter_end=? WHERE ((src=? AND dst=?) OR (src=? AND dst=?)) "
                  "AND chapter_start<? AND chapter_end>=?", (frm - 1, src, dst, dst, src, frm, frm))
        # 开新关系（自 frm 起全程有效）
        c.execute("INSERT OR REPLACE INTO relations(src,dst,type,strength,note,chapter_start,chapter_end)"
                  " VALUES(?,?,?,?,?,?,9999)", (src, dst, typ, st, note, frm))
        msgs.append(f"  + {src}↔{dst} → [{typ},{st:+d}] 自第{frm}章（旧关系截至第{frm-1}章）✅")
    c.commit(); c.close()
    return ("relation：\n" + "\n".join(msgs)) if msgs else "relation：无写入"


def apply_interactions(n, data):
    """把本章角色交互简记追加进 追踪/交互记录.md（供重逢回顾防走形）。"""
    ias = data.get("interactions") or []
    if not ias:
        return "interaction：提案为空，跳过"
    if not os.path.exists(INTERLOG):
        head = ("# 交互记录账本（角色历次交互简记·防走形）\n\n"
                "> 重逢前 `nv interact log A B` 回顾，避免人物关系前后走形。\n\n"
                "| 章次 | 角色A | 角色B | 互动概要 | 影响/遗留 |\n|----|------|------|---------|----------|\n")
        open(INTERLOG, "w", encoding="utf-8").write(head)
    # 去重：同章同一对已记则跳过
    _, rows = table_rows_with_idx(INTERLOG)
    seen = {(ledger.chap_num(c[0]), frozenset((c[1], c[2]))) for _i, c in rows if len(c) >= 3}
    added = 0
    for it in ias:
        a, b = (it.get("a") or "").strip(), (it.get("b") or "").strip()
        summ = (it.get("summary") or "").strip()
        if not a or not b or not summ:
            continue
        if (n, frozenset((a, b))) in seen:
            continue
        table_append(INTERLOG, [f"{n:03d}", a, b, summ, (it.get("leftover") or "")])
        seen.add((n, frozenset((a, b)))); added += 1
    return f"interaction：交互记录 +{added} 行 ✅" if added else "interaction：无新增（已记）"


APPLIERS = {"memory": apply_memory, "timeline": apply_timeline, "event": apply_events,
            "foreshadow": apply_foreshadow, "entity": apply_entity, "relation": apply_relations,
            "interaction": apply_interactions}


# ---------- 子命令 ----------
def cmd_diff(n):
    p = os.path.join(WORKSPACE, f"{n:03d}", "state_diff.md")
    if os.path.exists(p):
        print(open(p, encoding="utf-8").read())
    else:
        print(json.dumps(load_json(n), ensure_ascii=False, indent=2))


def cmd_apply(n, accept, force, reject_item):
    data = load_json(n)
    dec = load_decisions(n)
    if reject_item and reject_item not in dec["rejected"]:
        dec["rejected"].append(reject_item)
    cats = accept.split(",") if accept else CATS
    cats = [c.strip() for c in cats if c.strip() in CATS]
    print(f"# 回写第{n}章状态变更　类别：{'/'.join(cats)}\n")
    if dec["rejected"]:
        print(f"（已驳回项：{dec['rejected']}）\n")
    for cat in cats:
        if cat in dec["applied"] and not force:
            print(f"- {cat}：早前已 apply（{dec['applied'][cat]}），跳过。重写加 --force"); continue
        # 过滤被 reject 的 foreshadow/entity 项
        d2 = json.loads(json.dumps(data))
        if cat == "foreshadow":
            d2["foreshadowing"] = [f for f in d2.get("foreshadowing", [])
                                   if f.get("id") not in dec["rejected"]]
        if cat == "entity":
            d2["entity_changes"] = [e for e in d2.get("entity_changes", [])
                                    if e.get("entity") not in dec["rejected"]]
        msg = APPLIERS[cat](n, d2)
        print("- " + msg)
        dec["applied"][cat] = time.strftime("%Y%m%d-%H%M%S")
    save_decisions(n, dec)
    print(f"\n📒 决策已记 → {decisions_path(n)}")
    print("⚠ 写入行带 （Derived 待核） 标记；关系演进请另用 nv kg rel-set。复核后可删标记。")


def cmd_reject(n, item):
    dec = load_decisions(n)
    if item not in dec["rejected"]:
        dec["rejected"].append(item)
    save_decisions(n, dec)
    print(f"✅ 已驳回第{n}章的 {item}（apply 时将跳过）")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("diff"); d.add_argument("n", type=int)
    a = sub.add_parser("apply"); a.add_argument("n", type=int)
    a.add_argument("--accept", default=""); a.add_argument("--force", action="store_true")
    a.add_argument("--reject-item", dest="reject_item", default="")
    r = sub.add_parser("reject"); r.add_argument("n", type=int)
    r.add_argument("--item", required=True)
    args = ap.parse_args()
    if args.cmd == "diff":
        cmd_diff(args.n)
    elif args.cmd == "apply":
        cmd_apply(args.n, args.accept, args.force, args.reject_item)
    elif args.cmd == "reject":
        cmd_reject(args.n, args.item)


if __name__ == "__main__":
    main()

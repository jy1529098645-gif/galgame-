# -*- coding: utf-8 -*-
"""
动态账本注入 / 分片 (ledger.py)
================================
补上工具链最大的断点：写新章时，把 追踪/*.md 这些【随章演进的动态状态】按
"出场角色 + 当前章次"切片注入——而不只是 kg.db 的静态关系。

子命令：
  inject   给定出场角色(+--at 章次)，输出"当下动态状态"注入块：
           各角色最新状态、忘却清单(主角)、时间线邻章、仍在生效的事件、相关/到期伏笔
  foreshadow  列出（到 --at 为止）到期/逾期未收的伏笔，写前提醒
  shard    把 追踪/实体状态.md 按 ### 角色拆成 追踪/实体/<名>.md（原档备份+转成索引）
  reindex  从 追踪/实体/*.md 重新生成 追踪/实体状态.md 索引

用法：
  uv run 工具/ledger.py inject --characters 莱 艾德 --at 66
  uv run 工具/ledger.py foreshadow --at 66
  uv run 工具/ledger.py shard
"""
import argparse, os, re, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402
ROOT = nvlib.project()                  # 项目数据根（可按书切换）
TRACK = os.path.join(ROOT, "追踪")
ENT_DIR = os.path.join(TRACK, "实体")
ENT_MONO = os.path.join(TRACK, "实体状态.md")
KG_DB = nvlib.state("kg.db")            # 本书专属：<project>/.nv/kg.db

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


# ---------- 通用 ----------
def chap_num(s):
    """从一段文字里抽第一个章次数字：'第066章'/'截至第65章'/'ch12' → int。无则 None。"""
    if not s:
        return None
    m = re.search(r"第\s*0*(\d+)\s*章", s) or re.search(r"ch\s*0*(\d+)", s, re.I) or re.search(r"^\s*\|?\s*0*(\d+)\b", s)
    return int(m.group(1)) if m else None


def safe_name(name):
    return re.sub(r'[\\/:*?"<>|]', "_", name).strip()


def short_name(heading):
    """'莱（主角）' → '莱'；'银吊坠（莱左胸·封印·裂纹账本）' → '银吊坠'。"""
    return re.split(r"[（(]", heading.strip(), 1)[0].strip()


# ---------- 别名解析（借 kg.db） ----------
def kg_resolve(name):
    if not os.path.exists(KG_DB):
        return name
    try:
        c = sqlite3.connect(KG_DB)
        row = c.execute("SELECT name FROM entities WHERE name=?", (name,)).fetchone()
        if row:
            c.close(); return row[0]
        for n, al in c.execute("SELECT name, aliases FROM entities"):
            if al and name in al.split("、"):
                c.close(); return n
        c.close()
    except Exception:
        pass
    return name


def _strip_anno(s):
    """去掉名字里的括号注释：'陆沉（主角）' → '陆沉'。"""
    import re as _re
    return _re.sub(r"[（(].*?[)）]", "", s or "").strip()


def kg_known(name):
    """容错判定 name 是否已在 kg 登记：精确名 / 别名 / 去注释基名（陆沉≈陆沉（主角））。
    比 kg_resolve 宽容，专供 validate 的"出场人物在库"校验，消除"陆沉（主角）"这类假报。"""
    import re as _re
    if not name or not os.path.exists(KG_DB):
        return False
    base = _strip_anno(name)
    try:
        c = sqlite3.connect(KG_DB)
        for n, al in c.execute("SELECT name, aliases FROM entities"):
            if n == name or _strip_anno(n) == base:
                c.close(); return True
            if al:
                parts = [p.strip() for p in _re.split(r"[、,，]", al) if p.strip()]
                if name in parts or any(_strip_anno(p) == base for p in parts):
                    c.close(); return True
        c.close()
    except Exception:
        pass
    return False


# ---------- 解析实体账本（兼容 monolith 与分片） ----------
def parse_sections(text):
    """把实体账本文本解析为 [{heading, short, category, body}]。"""
    out, cat, cur = [], "", None
    for line in text.splitlines():
        if line.startswith("## ") and not line.startswith("### "):
            cat = line[3:].strip()
        elif line.startswith("### "):
            if cur:
                out.append(cur)
            head = line[4:].strip()
            cur = {"heading": head, "short": short_name(head), "category": cat, "body": []}
        elif cur is not None:
            cur["body"].append(line)
    if cur:
        out.append(cur)
    for s in out:
        s["body"] = "\n".join(s["body"]).strip()
    return out


def load_entities():
    """优先读分片 追踪/实体/*.md；否则读 monolith。返回 section 列表。"""
    if os.path.isdir(ENT_DIR):
        files = [f for f in os.listdir(ENT_DIR) if f.endswith(".md")]
        if files:
            secs = []
            for fn in sorted(files):
                txt = open(os.path.join(ENT_DIR, fn), encoding="utf-8").read()
                secs.extend(parse_sections(txt))
            return secs
    if os.path.exists(ENT_MONO):
        return parse_sections(open(ENT_MONO, encoding="utf-8").read())
    return []


def parse_persona_cards():
    """从 设定/人物.md 解析每个角色的【行为逻辑】【当前目标】，做动机锚点。返回 {short: {logic, goal}}。"""
    p = os.path.join(ROOT, "设定", "人物.md")
    if not os.path.exists(p):
        return {}
    cards, cur, short = {}, None, None
    for line in open(p, encoding="utf-8").read().splitlines():
        if line.startswith("## ") and not line.startswith("### "):
            head = line[3:].strip().lstrip("★ ").strip()
            short = short_name(re.split(r"[—\-]", head, 1)[0])
            cur = {"head": head, "logic": "", "goal": ""}
            cards[short] = cur
        elif cur is not None:
            t = line.strip()
            if "行为逻辑" in t and "：" in t:
                cur["logic"] = t.split("：", 1)[1].strip()
            elif "当前目标" in t and "：" in t:
                cur["goal"] = t.split("：", 1)[1].strip()
    return cards


_PROT = None


def protagonist():
    """本书主角名（跟当前书走，不写死）：取 设定/人物.md 第一个『（主角…）』；
    退一步取实体账本中标『主角』者 / 第一个实体；都没有则返回『主角』。"""
    global _PROT
    if _PROT is not None:
        return _PROT
    p = os.path.join(ROOT, "设定", "人物.md")
    first = ""
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            if line.startswith("## ") and not line.startswith("### "):
                m = re.match(r"##\s*(.+?)([（(]|$)", line)
                cand = short_name(m.group(1)) if m else ""
                if cand and "主角" in line:
                    _PROT = cand; return cand
                if cand and not first:
                    first = cand
    if not first:
        secs = load_entities()
        for s in secs:
            if "主角" in s["heading"]:
                first = s["short"]; break
        if not first and secs:
            first = secs[0]["short"]
    _PROT = first or "主角"
    return _PROT


def find_entity(secs, name):
    canon = kg_resolve(name)
    for s in secs:
        if s["short"] == name or s["short"] == canon:
            return s
    for s in secs:                       # 退一步：标题包含
        if name in s["heading"] or canon in s["heading"]:
            return s
    return None


def slice_body(body, at, keep=6):
    """按章次切片：保留'当前状态/截至'行 + 章次<=at 的最后 keep 条子弹 + 抬头非子弹描述。"""
    lines = body.splitlines()
    head_desc, bullets = [], []
    for ln in lines:
        if ln.lstrip().startswith("- "):
            bullets.append(ln)
        elif not bullets:                # 子弹之前的外貌/描述行，保留
            if ln.strip():
                head_desc.append(ln)
    if at is None:
        kept = bullets[-keep:] if len(bullets) > keep else bullets
        return "\n".join(head_desc + kept).strip()
    base, chap_bullets = [], []
    for b in bullets:
        cn = chap_num(b)
        if cn is None:                   # 无章次（如"当前状态"总览）→ 常驻保留
            base.append(b)
        elif cn <= at:
            chap_bullets.append((cn, b))
    chap_bullets.sort(key=lambda x: x[0])
    tail = [b for _, b in chap_bullets[-keep:]]
    return "\n".join(head_desc + base + tail).strip()


# ---------- 表格账本读取 ----------
def read_table(path):
    """读 markdown 表格，返回 [行的单元格列表]（跳过表头与分隔行）。"""
    if not os.path.exists(path):
        return []
    rows, seen_sep = [], False
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):   # 分隔行
            seen_sep = True; continue
        if not seen_sep:                                 # 表头之前/表头行
            continue
        rows.append(cells)
    return rows


# ---------- inject ----------
def inject(names, at=None):
    print(inject_text(names, at))


def inject_text(names, at=None):
    secs = load_entities()
    out = []
    tag = f"（截至第{at}章）" if at else "（最新）"
    out.append(f"## 动态状态注入{tag}\n")

    # ① 角色/实体当前状态
    out.append("### 出场实体·当前状态")
    want_protagonist = False
    for nm in names:
        s = find_entity(secs, nm)
        if not s:
            out.append(f"\n**{nm}**：（账本暂无，建议写后补 追踪/实体状态.md）")
            continue
        if "主角" in s["heading"] or s["short"] == protagonist():
            want_protagonist = True
        body = slice_body(s["body"], at)
        out.append(f"\n**{s['heading']}**\n{body}")

    # ②动机锚点：每个出场角色的行为逻辑+当前目标。写前对着它写，保证每个动作有动机。
    cards = parse_persona_cards()
    anchors = []
    for nm in names:
        card = cards.get(nm) or next((v for k, v in cards.items() if nm in k or nm in v.get("head", "")), None)
        if card and (card["logic"] or card["goal"]):
            anchors.append((card.get("head", nm), card["logic"], card["goal"]))
    if anchors:
        out.append("\n### 动机锚点（行为逻辑·当前目标——每个动作都要对得上）")
        for head, logic, goal in anchors:
            out.append(f"\n**{head}**")
            if logic:
                out.append(f"- 行为逻辑：{logic[:300]}")
            if goal:
                g = goal if len(goal) <= 360 else "…" + goal[-360:]
                out.append(f"- 当前目标：{g}")

    # ③ 忘却清单（主角动力代价，写涉及失忆章必读）
    if want_protagonist:
        rows = read_table(os.path.join(TRACK, "忘却清单.md"))
        rel = [r for r in rows if chap_num(r[0]) is not None and (at is None or chap_num(r[0]) <= at)]
        if rel:
            out.append("\n### 忘却清单（力量代价·不可与既有失真矛盾）")
            for r in rel[-6:]:
                out.append("- " + " ｜ ".join(c for c in r if c))

    # ③ 时间线·邻章（定位当前故事时间/季节）
    if at is not None:
        rows = read_table(os.path.join(TRACK, "时间线与季节.md"))
        near = [r for r in rows if chap_num(r[0]) in (at, at - 1, at - 2)]
        if near:
            out.append("\n### 时间线·邻章（保持时间/季节连续）")
            for r in near:
                out.append("- " + " ｜ ".join(c for c in r if c))

    # ④ 仍在生效的事件影响
    rows = read_table(os.path.join(TRACK, "事件影响.md"))
    ongoing = [r for r in rows if len(r) >= 6 and "是" not in r[5]]   # 是否已收束 != 是
    if ongoing:
        out.append("\n### 仍在生效的事件后果（不可写完就忘）")
        for r in ongoing[:8]:
            out.append(f"- {r[0]}（{r[1]}）：{r[4] if len(r) > 4 else ''}")

    # ⑤ 相关/到期伏笔
    fr = foreshadow_rows(names, at)
    if fr:
        out.append("\n### 相关/到期伏笔（考虑回收或推进）")
        for r, why in fr:
            out.append(f"- [{r[0]}] {r[1][:60]}…（状态：{r[4]}；{why}）")

    return "\n".join(out)


# ---------- foreshadow ----------
def foreshadow_rows(names=None, at=None, window=10):
    """挑选与出场角色相关、或临近/逾期回收的未收伏笔。返回 [(row, 原因)]。"""
    rows = read_table(os.path.join(TRACK, "伏笔与回收.md"))
    picked = []
    for r in rows:
        if len(r) < 6:
            continue
        status = r[4]
        if "已收" in status:
            continue
        content, expect, note = r[1], r[3], r[5]
        why = None
        if names and any(nm in content or nm in note for nm in names):
            why = "与出场角色相关"
        ec = chap_num(expect)
        if at is not None and ec is not None:
            if ec < at:
                why = "⚠逾期未收"
            elif ec <= at + window:
                why = why or "临近回收窗口"
        if why:
            picked.append((r, why))
    # 逾期优先
    picked.sort(key=lambda x: 0 if "逾期" in x[1] else 1)
    return picked


def foreshadow(at=None):
    rows = foreshadow_rows(None, at)
    print(f"# 伏笔提醒（截至第{at}章）\n" if at else "# 伏笔提醒\n")
    if not rows:
        print("（无临近/逾期伏笔）"); return
    for r, why in rows:
        print(f"- [{r[0]}] {why}：{r[1][:70]}\n    预计回收：{r[3]}｜状态：{r[4]}")


# ---------- shard / reindex ----------
def _write_index(secs):
    lines = ["# 实体状态账本·索引（已分片）\n",
             "> 真相源已迁至 `追踪/实体/<名>.md`，每实体一档（写后只改对应分片）。",
             "> 本文件由 `ledger.py reindex` 自动生成，请勿手改。\n"]
    by_cat = {}
    for s in secs:
        by_cat.setdefault(s["category"] or "其他", []).append(s)
    for cat, items in by_cat.items():
        lines.append(f"\n## {cat}")
        for s in items:
            fn = safe_name(s["short"]) + ".md"
            first = next((l for l in s["body"].splitlines() if l.strip()), "")
            lines.append(f"- [{s['heading']}](实体/{fn})　{first[:50].lstrip('- ')}")
    open(ENT_MONO, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def shard(force=False):
    if not os.path.exists(ENT_MONO):
        sys.exit("找不到 追踪/实体状态.md")
    if os.path.isdir(ENT_DIR) and any(f.endswith(".md") for f in os.listdir(ENT_DIR)) and not force:
        sys.exit(f"{ENT_DIR} 已有分片。如需重切请加 --force")
    secs = parse_sections(open(ENT_MONO, encoding="utf-8").read())
    if not secs:
        sys.exit("未解析到任何 ### 实体小节，已中止（未改动）")
    # 备份
    bdir = os.path.join(TRACK, ".backup"); os.makedirs(bdir, exist_ok=True)
    open(os.path.join(bdir, "实体状态.md.bak"), "w", encoding="utf-8").write(
        open(ENT_MONO, encoding="utf-8").read())
    os.makedirs(ENT_DIR, exist_ok=True)
    for s in secs:
        fn = os.path.join(ENT_DIR, safe_name(s["short"]) + ".md")
        body = f"### {s['heading']}\n{s['body']}\n"
        open(fn, "w", encoding="utf-8").write(body)
    _write_index(secs)
    print(f"✅ 分片完成：{len(secs)} 个实体 → {ENT_DIR}/")
    print(f"   原档已备份 → {os.path.join(bdir, '实体状态.md.bak')}")
    print(f"   索引已生成 → {ENT_MONO}")


def reindex():
    secs = load_entities()
    if not secs:
        sys.exit("无分片可索引")
    _write_index(secs)
    print(f"✅ 索引已更新（{len(secs)} 个实体）→ {ENT_MONO}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("inject"); i.add_argument("--characters", nargs="+", required=True)
    i.add_argument("--at", type=int, default=None)
    f = sub.add_parser("foreshadow"); f.add_argument("--at", type=int, default=None)
    s = sub.add_parser("shard"); s.add_argument("--force", action="store_true")
    sub.add_parser("reindex")
    a = ap.parse_args()
    if a.cmd == "inject": inject(a.characters, a.at)
    elif a.cmd == "foreshadow": foreshadow(a.at)
    elif a.cmd == "shard": shard(a.force)
    elif a.cmd == "reindex": reindex()


if __name__ == "__main__":
    main()

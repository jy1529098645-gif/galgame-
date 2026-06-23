# -*- coding: utf-8 -*-
"""
知识图谱 + 动态注入引擎 (kg.py)
================================
借鉴 NovelForge / NovelWriter 的核心思路：把人物/势力/地点及其关系存进 SQLite，
写每一章时【只抽取当下相关的设定】注入给 AI，而不是把整本设定堆上去——根治长篇
"设定漂移"。同一张图谱也能喂给 swarm.py（群演）和 council.py（议事会）。

子命令：
  build   从小说文本/设定文件抽取实体与关系，写入 工具/kg.db
  inject  给定出场人物，输出"当下相关设定"的紧凑上下文块（写作时贴进 prompt）
  graph   打印关系网络速览
  list    列出所有实体

用法：
  uv run --with openai 工具/kg.py build  --source "C:/Users/ZestYi/Downloads/我，启迪魔导师-通用格式.txt"
  uv run --with openai 工具/kg.py inject --characters 莱 艾德 月
  uv run --with openai 工具/kg.py graph
"""

import argparse, json, os, re, sqlite3, sys

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402  仅用于项目感知的状态库路径


def _db():
    return nvlib.state("kg.db")   # 本书专属：<project>/.nv/kg.db


# ---------- DB ----------
def conn():
    c = sqlite3.connect(_db())
    c.execute("""CREATE TABLE IF NOT EXISTS entities(
        name TEXT PRIMARY KEY, type TEXT, aliases TEXT, faction TEXT, summary TEXT)""")
    # 关系表带【时间态】：同一对实体的关系可随章次演进（敌→盟），用 chapter_start/end 区间表达。
    c.execute("""CREATE TABLE IF NOT EXISTS relations(
        src TEXT, dst TEXT, type TEXT, strength INTEGER, note TEXT,
        chapter_start INTEGER DEFAULT 0, chapter_end INTEGER DEFAULT 9999,
        PRIMARY KEY(src, dst, type, chapter_start))""")
    _migrate_relations(c)
    return c


def _migrate_relations(c):
    """旧库 relations 无 chapter_start/end → 原地升级为时间态表（旧关系视为全程有效 0-9999）。"""
    cols = [r[1] for r in c.execute("PRAGMA table_info(relations)")]
    if "chapter_start" in cols:
        return
    c.execute("ALTER TABLE relations RENAME TO relations_old")
    c.execute("""CREATE TABLE relations(
        src TEXT, dst TEXT, type TEXT, strength INTEGER, note TEXT,
        chapter_start INTEGER DEFAULT 0, chapter_end INTEGER DEFAULT 9999,
        PRIMARY KEY(src, dst, type, chapter_start))""")
    c.execute("""INSERT INTO relations(src,dst,type,strength,note,chapter_start,chapter_end)
                 SELECT src,dst,type,strength,note,0,9999 FROM relations_old""")
    c.execute("DROP TABLE relations_old")
    c.commit()
    print("ℹ️ 已把 relations 升级为时间态（旧关系标记为全程 0-9999 有效）")


# ---------- LLM 抽取 ----------
def load_keys():
    cfg, p = {}, os.path.join(HERE, ".keys.env")
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1); cfg[k.strip()] = v.strip()
    return cfg


def extract_json(text, kind="object"):
    text = re.sub(r"```(json)?", "", text or "")
    m = re.search(r"\{.*\}" if kind == "object" else r"\[.*\]", text, re.S)
    if not m: return None
    try: return json.loads(m.group(0))
    except Exception: return None


EXTRACT_SYS = (
    "你是小说知识图谱抽取器。从给定文本中抽取【人物、势力/组织、重要地点】三类实体，"
    "以及实体之间的【有向关系】。关系类型如：亲情/爱情/友情/师徒/同盟/竞争/仇敌/"
    "利用/隶属/守护/驻地等；强度 -5(死敌)到 +5(生死之交)。只输出 JSON。"
)


def _gather_text(source):
    """source 可以是单文件，也可以是目录（合并目录下所有 .md/.txt）。"""
    src = source if os.path.isabs(source) else nvlib.ppath(source)
    if os.path.isdir(src):
        parts = []
        for root, _, files in os.walk(src):
            for fn in sorted(files):
                if fn.lower().endswith((".md", ".txt")):
                    p = os.path.join(root, fn)
                    parts.append(f"### 文件：{os.path.relpath(p, src)}\n" +
                                 open(p, encoding="utf-8", errors="ignore").read())
        return "\n\n".join(parts)
    return open(src, encoding="utf-8", errors="ignore").read()


def _chunk(text, size=28000, overlap=1500):
    """按字符切块，块间留少量重叠，避免跨块实体丢失。"""
    if len(text) <= size:
        return [text]
    chunks, i = [], 0
    while i < len(text):
        chunks.append(text[i:i + size])
        i += size - overlap
    return chunks


EXTRACT_SCHEMA = ('{"entities":[{"name":"名称","type":"人物/势力/地点","aliases":["别名"],'
                  '"faction":"所属势力或空","summary":"一句话简介"}],'
                  '"relations":[{"src":"A","dst":"B","type":"关系类型","strength":整数,"note":"一句话"}]}')


def build(source):
    from openai import OpenAI
    cfg = load_keys()
    client = OpenAI(api_key=cfg["DEEPSEEK_API_KEY"],
                    base_url=cfg.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"), timeout=180)
    model = cfg.get("DEEPSEEK_MODEL", "deepseek-chat")

    text = _gather_text(source)
    chunks = _chunk(text)
    print(f"🔍 调用 DeepSeek 抽取知识图谱…（全文 {len(text)} 字，分 {len(chunks)} 块，整本不截断）")

    c = conn()
    ne = nr = 0
    for idx, ck in enumerate(chunks):
        user = (f"【文本（第 {idx+1}/{len(chunks)} 块）】\n{ck}\n\n请抽取实体与关系。人物要给出别名"
                f"（如『莱』和『启迪魔导师』『银发少年』是同一人，放进 aliases）。严格按结构输出 JSON：\n{EXTRACT_SCHEMA}")
        try:
            r = client.chat.completions.create(model=model, temperature=0.3,
                    messages=[{"role": "system", "content": EXTRACT_SYS}, {"role": "user", "content": user}])
            data = extract_json(r.choices[0].message.content, kind="object")
        except Exception as e:
            print(f"   ⚠️ 第 {idx+1} 块失败：{e}"); continue
        if not data:
            print(f"   ⚠️ 第 {idx+1} 块未返回合法 JSON，跳过"); continue
        for e in data.get("entities", []):
            if not e.get("name"): continue
            # 合并别名：若实体已存在，并集 aliases
            old = c.execute("SELECT aliases FROM entities WHERE name=?", (e["name"],)).fetchone()
            al = set((e.get("aliases") or []))
            if old and old[0]:
                al |= set(old[0].split("、"))
            c.execute("INSERT OR REPLACE INTO entities VALUES(?,?,?,?,?)",
                      (e["name"], e.get("type", "人物"), "、".join(sorted(a for a in al if a)),
                       e.get("faction", ""), e.get("summary", ""))); ne += 1
        for r0 in data.get("relations", []):
            if not r0.get("src") or not r0.get("dst"): continue
            try: st = int(r0.get("strength", 0))
            except Exception: st = 0
            # 文本抽取出的关系默认全程有效(0-9999)；需要时态用 rel-set 手工标注区间。
            c.execute("INSERT OR REPLACE INTO relations(src,dst,type,strength,note,chapter_start,chapter_end)"
                      " VALUES(?,?,?,?,?,0,9999)",
                      (r0["src"], r0["dst"], r0.get("type", ""), st, r0.get("note", ""))); nr += 1
        c.commit()
        print(f"   ✓ 第 {idx+1}/{len(chunks)} 块完成")
    tot_e = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    tot_r = c.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
    c.close()
    print(f"✅ 完成。库内现有 {tot_e} 个实体、{tot_r} 条关系 → {_db()}")


# ---------- 动态注入 ----------
def resolve(c, name):
    """按名称或别名解析到标准实体名。"""
    row = c.execute("SELECT name FROM entities WHERE name=?", (name,)).fetchone()
    if row: return row[0]
    for n, al in c.execute("SELECT name, aliases FROM entities"):
        if al and name in al.split("、"): return n
    return name


def inject(names, between=False, at=None):
    print(inject_text(names, between=between, at=at))


def inject_text(names, between=False, at=None):
    c = conn()
    targets = [resolve(c, n) for n in names]
    tset = set(targets)
    tag_at = f"（截至第{at}章）" if at is not None else ""
    out = [f"## 本章相关设定（动态注入）{tag_at}\n"]
    out.append("### 出场实体")
    for n in targets:
        row = c.execute("SELECT type, aliases, faction, summary FROM entities WHERE name=?", (n,)).fetchone()
        if row:
            typ, al, fac, summ = row
            extra = f"（别名：{al}）" if al else ""
            extra += f"｜势力：{fac}" if fac else ""
            out.append(f"- **{n}**[{typ}]{extra}：{summ}")
        else:
            out.append(f"- **{n}**：（图谱中暂无，建议补充）")
    title = "### 在场角色之间的关系" if between else "### 相关关系"
    out.append("\n" + title)
    seen = set()
    for n in targets:
        for src, dst, typ, st, note, cs, ce in c.execute(
                "SELECT src,dst,type,strength,note,chapter_start,chapter_end FROM relations "
                "WHERE src=? OR dst=?", (n, n)):
            # 时间态过滤：给定 --at 时，只保留该章次有效的关系版本（防止带出还没发生/已失效的关系）
            if at is not None and not (cs <= at <= ce):
                continue
            key = (src, dst, typ, cs)
            if key in seen: continue
            seen.add(key)
            both = src in tset and dst in tset
            # --between：只保留两端都在出场集合里的关系（防剧透：不带出未来才认识的人）
            if between and not both:
                continue
            span = "" if (cs == 0 and ce == 9999) else f"[ch{cs}-{'∞' if ce == 9999 else ce}]"
            tag = "　★" if both else ""
            out.append(f"- {src} —[{typ},{st:+d}]{span}→ {dst}　{note}{tag}")
    c.close()
    return "\n".join(out)


def rel_set(src, dst, typ, strength=0, frm=0, to=9999, note=""):
    """手工标注一条【时间态】关系（敌→盟这种演进，用两条不同区间的记录表达）。"""
    c = conn()
    c.execute("INSERT OR REPLACE INTO relations(src,dst,type,strength,note,chapter_start,chapter_end)"
              " VALUES(?,?,?,?,?,?,?)", (src, dst, typ, int(strength), note, int(frm), int(to)))
    c.commit(); c.close()
    print(f"✅ 关系已记：{src} —[{typ},{int(strength):+d}][ch{frm}-{to}]→ {dst}　{note}")


def rel_history(a, b):
    """看一对实体（人物/势力）的关系演变史：按起始章次排，画出敌↔盟随剧情的变化。"""
    c = conn()
    a2, b2 = resolve(c, a), resolve(c, b)
    rows = list(c.execute("SELECT src,dst,type,strength,note,chapter_start,chapter_end FROM relations "
                          "WHERE (src=? AND dst=?) OR (src=? AND dst=?) ORDER BY chapter_start",
                          (a2, b2, b2, a2)))
    print(f"# 关系演变史 · {a2} ↔ {b2}（{len(rows)} 段）\n")
    if not rows:
        print("（kg 中暂无这对关系。用 nv kg rel-set 标注，或写后 nv apply <章> --accept relation 自动演进。）")
        c.close(); return
    for src, dst, typ, st, note, cs, ce in rows:
        span = f"第{cs}章" + ("起" if ce == 9999 else f"–第{ce}章")
        bar = "盟" if st > 0 else ("敌" if st < 0 else "中")
        print(f"  [{span}] {src} —[{typ}, {st:+d}·{bar}]→ {dst}　{note}")
    c.close()


def graph():
    c = conn()
    rows = list(c.execute("SELECT src,dst,type,strength,note,chapter_start,chapter_end "
                          "FROM relations ORDER BY abs(strength) DESC"))
    print(f"# 关系网络（共 {len(rows)} 条）\n")
    for src, dst, typ, st, note, cs, ce in rows:
        span = "" if (cs == 0 and ce == 9999) else f"[ch{cs}-{'∞' if ce == 9999 else ce}]"
        print(f"{src} —[{typ}, {st:+d}]{span}→ {dst}　{note}")
    c.close()


def list_entities():
    c = conn()
    by = {}
    for n, t, al, fac, summ in c.execute("SELECT name,type,aliases,faction,summary FROM entities"):
        by.setdefault(t, []).append((n, al, fac, summ))
    for t, items in by.items():
        print(f"\n## {t}（{len(items)}）")
        for n, al, fac, summ in items:
            print(f"- {n}{'（'+al+'）' if al else ''}：{summ}")
    c.close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("--source", required=True)
    i = sub.add_parser("inject"); i.add_argument("--characters", nargs="+", required=True)
    i.add_argument("--between", action="store_true", help="只显示在场角色之间的关系（防剧透）")
    i.add_argument("--at", type=int, default=None, help="按章次过滤关系时间态（只留该章有效的关系）")
    rs = sub.add_parser("rel-set", help="手工标注一条时间态关系")
    rs.add_argument("--src", required=True); rs.add_argument("--dst", required=True)
    rs.add_argument("--type", required=True); rs.add_argument("--strength", type=int, default=0)
    rs.add_argument("--from", dest="frm", type=int, default=0)
    rs.add_argument("--to", type=int, default=9999); rs.add_argument("--note", default="")
    rh = sub.add_parser("rel-history", help="看一对实体的关系演变史"); rh.add_argument("a"); rh.add_argument("b")
    sub.add_parser("graph"); sub.add_parser("list")
    args = ap.parse_args()

    if args.cmd == "build": build(args.source)
    elif args.cmd == "inject": inject(args.characters, between=args.between, at=args.at)
    elif args.cmd == "rel-set": rel_set(args.src, args.dst, args.type, args.strength, args.frm, args.to, args.note)
    elif args.cmd == "rel-history": rel_history(args.a, args.b)
    elif args.cmd == "graph": graph()
    elif args.cmd == "list": list_entities()


if __name__ == "__main__":
    main()

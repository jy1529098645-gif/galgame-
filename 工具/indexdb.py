# -*- coding: utf-8 -*-
"""
派生只读索引库 (indexdb.py) —— Markdown 仍是 Canon，DB 只是查询/校验/看板的索引
================================================================================
**真相源永远是 追踪/*.md 与 章节/ frontmatter**。本库照搬 kg.py 已验证的"解析源→SQLite"
范式：随时 `nv index` 从 Markdown 全量重建派生表，喂给 validate/board/查询，绝不反向污染。

派生表（每次 build 重建）：chapters / foreshadows / events / memory_costs / timeline
状态表（build 不动，有生命周期）：audit_issues（open→accepted→fixed→ignored）

子命令：
  build                              从 Markdown 重建派生表（不动 audit_issues）
  query <表>                         快速查看某派生表
  issues list [--status S][--chapter N][--severity S]   列出质量债务
  issues ingest [--at N]             跑 validate 把硬错入库（去重）
  issues set <id> --status accepted|fixed|ignored|open  改某条 issue 状态
  issues stats                       质量债务统计

用法：
  uv run 工具/indexdb.py build
  uv run 工具/indexdb.py issues ingest --at 82
  uv run 工具/indexdb.py issues list --status open
"""
import argparse, os, sqlite3, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ledger, validate  # noqa: E402
import nvlib  # noqa: E402

ROOT = nvlib.project()
DB = nvlib.state("novel_index.db")      # 本书专属：<project>/.nv/novel_index.db
TRACK = os.path.join(ROOT, "追踪")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def conn():
    c = sqlite3.connect(DB)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS chapters(num INTEGER PRIMARY KEY, title TEXT, volume TEXT,
        characters TEXT, scene TEXT, wordcount TEXT, status TEXT, path TEXT);
    CREATE TABLE IF NOT EXISTS foreshadows(id TEXT PRIMARY KEY, content TEXT, plant TEXT,
        expect TEXT, status TEXT, note TEXT, plant_ch INTEGER, expect_ch INTEGER);
    CREATE TABLE IF NOT EXISTS events(name TEXT, occ TEXT, occ_ch INTEGER, duration TEXT,
        scope TEXT, ongoing TEXT, closed INTEGER);
    CREATE TABLE IF NOT EXISTS memory_costs(ch INTEGER PRIMARY KEY, force TEXT, crack TEXT,
        lost TEXT, level TEXT, status TEXT);
    CREATE TABLE IF NOT EXISTS timeline(ch INTEGER PRIMARY KEY, story_time TEXT, since_last TEXT,
        key_event TEXT, duration TEXT);
    CREATE TABLE IF NOT EXISTS audit_issues(id INTEGER PRIMARY KEY AUTOINCREMENT, chapter INTEGER,
        severity TEXT, dimension TEXT, location TEXT, problem TEXT, suggestion TEXT, evidence TEXT,
        source TEXT, status TEXT DEFAULT 'open', created TEXT);
    """)
    return c


# ---------- build：派生表全量重建 ----------
def build():
    c = conn()
    for t in ("chapters", "foreshadows", "events", "memory_costs", "timeline"):
        c.execute(f"DELETE FROM {t}")
    # chapters
    nc = 0
    for n, path, base in validate.chapter_files():
        fm = validate.parse_frontmatter(open(path, encoding="utf-8").read())
        c.execute("INSERT OR REPLACE INTO chapters VALUES(?,?,?,?,?,?,?,?)",
                  (n, fm.get("标题", ""), fm.get("卷", ""), fm.get("出场人物", ""),
                   fm.get("场景", ""), fm.get("字数", ""), fm.get("状态", ""), os.path.relpath(path, ROOT)))
        nc += 1
    # foreshadows
    nf = 0
    for r in ledger.read_table(os.path.join(TRACK, "伏笔与回收.md")):
        if len(r) < 6 or not r[0].strip():
            continue
        c.execute("INSERT OR REPLACE INTO foreshadows VALUES(?,?,?,?,?,?,?,?)",
                  (r[0], r[1], r[2], r[3], r[4], r[5], ledger.chap_num(r[2]), ledger.chap_num(r[3])))
        nf += 1
    # events
    ne = 0
    for r in ledger.read_table(os.path.join(TRACK, "事件影响.md")):
        if len(r) < 6:
            continue
        c.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)",
                  (r[0], r[1], ledger.chap_num(r[1]), r[2], r[3], r[4], 1 if "是" in r[5] else 0))
        ne += 1
    # memory_costs
    nm = 0
    for r in ledger.read_table(os.path.join(TRACK, "忘却清单.md")):
        if len(r) < 6:
            continue
        ch = ledger.chap_num(r[0])
        if ch is None:
            continue
        c.execute("INSERT OR REPLACE INTO memory_costs VALUES(?,?,?,?,?,?)",
                  (ch, r[1], r[2], r[3], r[4], r[5])); nm += 1
    # timeline
    nt = 0
    for r in ledger.read_table(os.path.join(TRACK, "时间线与季节.md")):
        if len(r) < 5:
            continue
        ch = ledger.chap_num(r[0])
        if ch is None:
            continue
        c.execute("INSERT OR REPLACE INTO timeline VALUES(?,?,?,?,?)",
                  (ch, r[1], r[2], r[3], r[4])); nt += 1
    c.commit()
    keep = c.execute("SELECT COUNT(*) FROM audit_issues").fetchone()[0]
    c.close()
    print(f"✅ 索引重建 → {DB}")
    print(f"   chapters {nc}｜foreshadows {nf}｜events {ne}｜memory_costs {nm}｜timeline {nt}")
    print(f"   audit_issues 保留 {keep} 条（生命周期表，build 不动）")


def query(table):
    c = conn()
    try:
        rows = list(c.execute(f"SELECT * FROM {table}"))
        cols = [d[0] for d in c.execute(f"SELECT * FROM {table} LIMIT 1").description]
    except Exception as e:
        print(f"查询失败：{e}"); return
    print(f"# {table}（{len(rows)} 行）　列：{cols}\n")
    for r in rows[:60]:
        print("  " + " ｜ ".join(str(x) for x in r))
    c.close()


# ---------- issues：质量债务生命周期 ----------
def issues_ingest(at=None):
    # 直接调 validate 的内部检查，拿结构化 issues（不打印）
    issues = []
    issues += validate.check_chapters(at)
    issues += validate.check_memory(at)
    issues += validate.check_foreshadow(at)
    issues += validate.check_events(at)
    issues += validate.check_timeline(at)
    issues += validate.check_alias()
    c = conn()
    added = 0
    import re
    for it in issues:
        chp = None
        m = re.search(r"第(\d+)", it.get("location", "")) or re.search(r"第(\d+)", it.get("problem", ""))
        if m:
            chp = int(m.group(1))
        dup = c.execute("SELECT id FROM audit_issues WHERE severity=? AND dimension=? AND "
                        "location=? AND problem=?",
                        (it["severity"], it["dimension"], it["location"], it["problem"])).fetchone()
        if dup:
            continue
        c.execute("INSERT INTO audit_issues(chapter,severity,dimension,location,problem,suggestion,"
                  "evidence,source,status,created) VALUES(?,?,?,?,?,?,?,?,'open',?)",
                  (chp, it["severity"], it["dimension"], it["location"], it["problem"],
                   it["suggestion"], it.get("evidence", ""), "validate", time.strftime("%Y%m%d")))
        added += 1
    c.commit(); c.close()
    print(f"✅ validate 硬错入库：新增 {added} 条（已去重）")


def issues_list(status=None, chapter=None, severity=None):
    c = conn()
    q = "SELECT id,chapter,severity,dimension,location,problem,status,source FROM audit_issues WHERE 1=1"
    args = []
    if status:
        q += " AND status=?"; args.append(status)
    if chapter is not None:
        q += " AND chapter=?"; args.append(chapter)
    if severity:
        q += " AND severity=?"; args.append(severity)
    q += " ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, id"
    rows = list(c.execute(q, args))
    print(f"# 质量债务（{len(rows)} 条）" + (f"·status={status}" if status else "") + "\n")
    icon = {"critical": "🔴", "major": "🟠", "minor": "🟡"}
    sicon = {"open": "□", "accepted": "▣", "fixed": "✅", "ignored": "⊘"}
    for i, ch, sev, dim, loc, prob, st, src in rows:
        print(f"  [{i}] {sicon.get(st,'?')}{st} {icon.get(sev,'·')}{sev}/{dim} {loc}")
        print(f"       {prob[:80]}")
    c.close()


def issues_set(iid, status):
    if status not in ("open", "accepted", "fixed", "ignored"):
        sys.exit("status 须为 open/accepted/fixed/ignored")
    c = conn()
    c.execute("UPDATE audit_issues SET status=? WHERE id=?", (status, iid))
    c.commit()
    n = c.total_changes
    c.close()
    print(f"✅ issue #{iid} → {status}" if n else f"⚠ 未找到 issue #{iid}")


def issues_stats():
    c = conn()
    print("# 质量债务统计\n")
    print("按状态：")
    for st, n in c.execute("SELECT status,COUNT(*) FROM audit_issues GROUP BY status"):
        print(f"  {st}: {n}")
    print("按严重度（仅未关闭）：")
    for sev, n in c.execute("SELECT severity,COUNT(*) FROM audit_issues WHERE status IN('open','accepted') GROUP BY severity"):
        print(f"  {sev}: {n}")
    print("按维度（仅未关闭）：")
    for dim, n in c.execute("SELECT dimension,COUNT(*) FROM audit_issues WHERE status IN('open','accepted') GROUP BY dimension ORDER BY COUNT(*) DESC"):
        print(f"  {dim}: {n}")
    c.close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    q = sub.add_parser("query"); q.add_argument("table")
    iss = sub.add_parser("issues")
    isub = iss.add_subparsers(dest="icmd", required=True)
    il = isub.add_parser("list")
    il.add_argument("--status"); il.add_argument("--chapter", type=int); il.add_argument("--severity")
    ig = isub.add_parser("ingest"); ig.add_argument("--at", type=int, default=None)
    iset = isub.add_parser("set"); iset.add_argument("id", type=int); iset.add_argument("--status", required=True)
    isub.add_parser("stats")
    a = ap.parse_args()
    if a.cmd == "build":
        build()
    elif a.cmd == "query":
        query(a.table)
    elif a.cmd == "issues":
        if a.icmd == "list": issues_list(a.status, a.chapter, a.severity)
        elif a.icmd == "ingest": issues_ingest(a.at)
        elif a.icmd == "set": issues_set(a.id, a.status)
        elif a.icmd == "stats": issues_stats()


if __name__ == "__main__":
    main()

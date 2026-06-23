# -*- coding: utf-8 -*-
"""
小说创作看板 (board.py) —— 本地可视化前端
==========================================
把自研工具的数据可视化在一个网页里：
  · 人物关系网络图（交互式，按类型着色，关系按亲疏红绿）
  · 实体清单（人物/势力/地点）
  · 群演涌现报告浏览
  · 议事记录浏览
  · 章节列表

启动： uv run --with flask 工具/board.py    （或 bash 工具/nv board）
然后浏览器开 http://localhost:8770
"""
import os, re, sqlite3, glob, json, sys
from flask import Flask, jsonify, request, Response, abort

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402  项目感知路径

ROOT = nvlib.project()
DB = nvlib.state("kg.db")
INDEX_DB = nvlib.state("novel_index.db")
SIM_DIR = nvlib.ppath("仿真记录")
COUNCIL_DIR = nvlib.ppath("议事记录")
AUDIT_DIR = nvlib.ppath("审稿记录")
CH_DIR = nvlib.ppath("章节")
TRACK_DIR = nvlib.ppath("追踪")
ENT_DIR = os.path.join(TRACK_DIR, "实体")
RESIDENTS = nvlib.state("居民档案.json")
ALLOWED = [SIM_DIR, COUNCIL_DIR, AUDIT_DIR, CH_DIR, TRACK_DIR]

app = Flask(__name__)


def _chap(s):
    m = re.search(r"第\s*0*(\d+)\s*章", s or "") or re.search(r"ch\s*0*(\d+)", s or "", re.I)
    return int(m.group(1)) if m else None


def _now_chapter():
    """当前进度章次 = 章节/ 里最大的 第NNN章。"""
    mx = 0
    for p in glob.glob(os.path.join(CH_DIR, "*.md")):
        n = _chap(os.path.basename(p))
        if n and n > mx:
            mx = n
    return mx


def _read_table(path):
    if not os.path.exists(path):
        return []
    rows, sep = [], False
    for line in open(path, encoding="utf-8"):
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            sep = True; continue
        if sep:
            rows.append(cells)
    return rows

TYPE_COLOR = {"人物": "#4f8cff", "势力": "#ff7a59", "地点": "#37c98b"}


@app.route("/api/graph")
def api_graph():
    if not os.path.exists(DB):
        return jsonify({"nodes": [], "edges": []})
    c = sqlite3.connect(DB)
    nodes, seen = [], set()
    for name, typ, al, fac, summ in c.execute("SELECT name,type,aliases,faction,summary FROM entities"):
        seen.add(name)
        nodes.append({"id": name, "label": name, "group": typ,
                      "color": TYPE_COLOR.get(typ, "#999"),
                      "title": f"[{typ}] {summ}" + (f"\n别名：{al}" if al else "")})
    edges = []
    for src, dst, typ, st, note in c.execute("SELECT src,dst,type,strength,note FROM relations"):
        for n in (src, dst):
            if n not in seen:
                seen.add(n); nodes.append({"id": n, "label": n, "group": "其他", "color": "#bbb"})
        color = "#37c98b" if st > 0 else ("#e0533d" if st < 0 else "#aaa")
        edges.append({"from": src, "to": dst, "label": typ, "title": f"{typ} {st:+d}　{note}",
                      "color": {"color": color}, "width": 1 + abs(st) * 0.5, "arrows": "to"})
    c.close()
    return jsonify({"nodes": nodes, "edges": edges})


@app.route("/api/entities")
def api_entities():
    if not os.path.exists(DB):
        return jsonify([])
    c = sqlite3.connect(DB)
    rows = [{"name": n, "type": t, "aliases": a, "faction": f, "summary": s}
            for n, t, a, f, s in c.execute("SELECT name,type,aliases,faction,summary FROM entities ORDER BY type,name")]
    c.close()
    return jsonify(rows)


@app.route("/api/files")
def api_files():
    kind = request.args.get("kind", "sim")
    out = []
    if kind == "sim":
        for p in sorted(glob.glob(os.path.join(SIM_DIR, "*", "涌现报告.md")), reverse=True):
            d = os.path.dirname(p)
            out.append({"name": os.path.basename(d), "path": p, "dir": os.path.basename(d)})
    elif kind == "council":
        for p in sorted(glob.glob(os.path.join(COUNCIL_DIR, "*.md")), reverse=True):
            out.append({"name": os.path.basename(p), "path": p})
    elif kind == "chapter":
        for p in sorted(glob.glob(os.path.join(CH_DIR, "*.md"))):
            out.append({"name": os.path.basename(p), "path": p})
    return jsonify(out)


@app.route("/api/file")
def api_file():
    path = request.args.get("path", "")
    rp = os.path.realpath(path)
    if not any(rp.startswith(os.path.realpath(d)) for d in ALLOWED):
        abort(403)
    if not os.path.exists(rp):
        abort(404)
    return Response(open(rp, encoding="utf-8", errors="ignore").read(), mimetype="text/plain; charset=utf-8")


@app.route("/api/sim")
def api_sim():
    """给定仿真目录名，从 data.json 算出每轮的立场均值/行动分布/谣言样本，供可视化。"""
    d = request.args.get("dir", "")
    path = os.path.join(SIM_DIR, d, "data.json")
    rp = os.path.realpath(path)
    if not rp.startswith(os.path.realpath(SIM_DIR)) or not os.path.exists(rp):
        abort(404)
    data = json.load(open(rp, encoding="utf-8"))
    rounds = data.get("rounds", [])

    def norm_action(a):
        a = a or ""
        buckets = [("逃亡", ["逃", "转移", "撤离", "避难"]), ("散播消息", ["散播", "散布", "传播", "传谣", "澄清", "传真相", "传递真相"]),
                   ("抢掠", ["抢", "掠", "趁乱"]), ("投机", ["投机", "发财", "牟利"]), ("参军", ["参军", "征兵", "扩军", "入伍", "从军"]),
                   ("救治", ["救治", "医", "安抚"]), ("祈祷", ["祈祷", "祈求", "信仰"]), ("隐匿", ["隐匿", "躲", "藏", "苟"]),
                   ("观望", ["观望", "等待", "按兵"])]
        for label, kws in buckets:
            if any(k in a for k in kws):
                return label
        return "其他"
    series = {"rounds": [], "empire_trust": [], "magic_view": [], "actions": [], "rumors": []}
    for r in rounds:
        ags = r.get("agents", [])
        if not ags:
            continue
        n = len(ags)
        series["rounds"].append(r.get("round"))
        series["empire_trust"].append(round(sum(a.get("empire_trust", 0) for a in ags) / n, 2))
        series["magic_view"].append(round(sum(a.get("magic_view", 0) for a in ags) / n, 2))
        ac = {}
        for a in ags:
            k = norm_action(a.get("action", ""))
            ac[k] = ac.get(k, 0) + 1
        series["actions"].append(ac)
        # 取几条有代表性的传闻（证人优先）
        rumors = [a.get("spread", "") for a in ags if a.get("is_witness") and a.get("spread")][:2] \
               + [a.get("spread", "") for a in ags if not a.get("is_witness") and a.get("spread")][:3]
        series["rumors"].append({"round": r.get("round"), "items": [x for x in rumors if x]})
    # 所有出现过的行动类型（给堆叠图用）
    allac = sorted({k for a in series["actions"] for k in a})
    series["action_keys"] = allac
    return jsonify(series)


@app.route("/api/foreshadow")
def api_foreshadow():
    """伏笔债务看板：按当前章次给每条未收伏笔判 overdue/warming/active。"""
    now = int(request.args.get("now", 0)) or _now_chapter()
    rows = _read_table(os.path.join(TRACK_DIR, "伏笔与回收.md"))
    out, stat = [], {"overdue": 0, "warming": 0, "active": 0, "paid": 0}
    for r in rows:
        if len(r) < 6:
            continue
        rid, content, plant, expect, status, note = r[:6]
        if "已收" in status:
            stat["paid"] += 1; continue
        ec = _chap(expect)
        risk = "active"
        if ec is not None:
            if ec < now:
                risk = "overdue"
            elif ec <= now + 8:
                risk = "warming"
        stat[risk] = stat.get(risk, 0) + 1
        out.append({"id": rid, "content": content, "plant": plant, "expect": expect,
                    "status": status, "note": note, "risk": risk})
    order = {"overdue": 0, "warming": 1, "active": 2}
    out.sort(key=lambda x: order.get(x["risk"], 3))
    return jsonify({"now": now, "stat": stat, "rows": out})


@app.route("/api/issues")
def api_issues():
    """审计看板：扫 审稿记录/ 最新报告，提取计数。"""
    out = []
    for p in sorted(glob.glob(os.path.join(AUDIT_DIR, "*.md")), reverse=True)[:40]:
        txt = open(p, encoding="utf-8", errors="ignore").read(1200)
        m = re.search(r"critical\s*(\d+).*?major\s*(\d+).*?minor\s*(\d+)", txt, re.S)
        c = {"critical": 0, "major": 0, "minor": 0}
        if m:
            c = {"critical": int(m.group(1)), "major": int(m.group(2)), "minor": int(m.group(3))}
        out.append({"name": os.path.basename(p), "path": p, **c})
    return jsonify(out)


@app.route("/api/quality")
def api_quality():
    """质量债务看板：读 novel_index.db 的 audit_issues（结构化·有生命周期）。"""
    if not os.path.exists(INDEX_DB):
        return jsonify({"rows": [], "stat": {}, "ready": False})
    c = sqlite3.connect(INDEX_DB)
    try:
        rows = [{"id": i, "chapter": ch, "severity": sev, "dimension": dim, "location": loc,
                 "problem": prob, "suggestion": sug, "status": st, "source": src}
                for i, ch, sev, dim, loc, prob, sug, st, src in c.execute(
                    "SELECT id,chapter,severity,dimension,location,problem,suggestion,status,source "
                    "FROM audit_issues ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'accepted' THEN 1 "
                    "ELSE 2 END, CASE severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, id")]
    except Exception:
        c.close(); return jsonify({"rows": [], "stat": {}, "ready": False})
    stat = {"open": 0, "accepted": 0, "fixed": 0, "ignored": 0,
            "critical": 0, "major": 0, "minor": 0}
    for r in rows:
        stat[r["status"]] = stat.get(r["status"], 0) + 1
        if r["status"] in ("open", "accepted"):
            stat[r["severity"]] = stat.get(r["severity"], 0) + 1
    c.close()
    return jsonify({"rows": rows, "stat": stat, "ready": True})


@app.route("/api/relations")
def api_relations():
    """关系演变：kg.db 全部关系（含时间态 chapter_start/end）。"""
    if not os.path.exists(DB):
        return jsonify([])
    c = sqlite3.connect(DB)
    out = []
    try:
        for src, dst, typ, st, note, cs, ce in c.execute(
                "SELECT src,dst,type,strength,note,chapter_start,chapter_end FROM relations "
                "ORDER BY src, chapter_start"):
            out.append({"src": src, "dst": dst, "type": typ, "strength": st, "note": note,
                        "from": cs, "to": ce, "timed": not (cs == 0 and ce == 9999)})
    except Exception:
        pass
    c.close()
    return jsonify(out)


@app.route("/api/interactions")
def api_interactions():
    """交互时间线：追踪/交互记录.md 流水。"""
    rows = _read_table(os.path.join(TRACK_DIR, "交互记录.md"))
    out = []
    for r in rows:
        if len(r) < 4:
            continue
        out.append({"chapter": _chap(r[0]) or 0, "a": r[1], "b": r[2],
                    "summary": r[3], "leftover": r[4] if len(r) > 4 else ""})
    out.sort(key=lambda x: x["chapter"])
    return jsonify(out)


@app.route("/api/state")
def api_state():
    """角色状态看板：列出 追踪/实体/ 分片（名 + 首行摘要）。"""
    out = []
    if os.path.isdir(ENT_DIR):
        for p in sorted(glob.glob(os.path.join(ENT_DIR, "*.md"))):
            txt = open(p, encoding="utf-8", errors="ignore").read()
            head = next((l for l in txt.splitlines() if l.startswith("### ")), "")[4:]
            first = next((l for l in txt.splitlines() if l.strip().startswith("- ")), "")[:90]
            out.append({"name": head or os.path.basename(p), "path": p, "summary": first})
    return jsonify(out)


@app.route("/api/opinion")
def api_opinion():
    """世界舆情看板：聚合 居民档案.json（按地点）。"""
    if not os.path.exists(RESIDENTS):
        return jsonify({"locations": []})
    try:
        res = json.load(open(RESIDENTS, encoding="utf-8"))
    except Exception:
        return jsonify({"locations": []})
    by = {}
    for r in res:
        by.setdefault(r.get("location", "未知"), []).append(r)
    locs = []
    for loc, people in by.items():
        n = len(people)
        et = sum(int(p.get("empire_trust", 0)) for p in people) / n
        mv = sum(int(p.get("magic_view", 0)) for p in people) / n
        moods, rumors = {}, []
        for p in people:
            moods[p.get("mood", "平静")] = moods.get(p.get("mood", "平静"), 0) + 1
            rumors.extend(p.get("beliefs", []))
        locs.append({"location": loc, "n": n, "empire_trust": round(et, 2),
                     "magic_view": round(mv, 2), "moods": moods,
                     "rumors": list(dict.fromkeys(rumors))[:6]})
    return jsonify({"locations": locs})


@app.route("/")
def index():
    return Response(PAGE, mimetype="text/html; charset=utf-8")


PAGE = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>小说创作看板</title>
<script src="https://unpkg.com/vis-network/standalone/umd/vis-network.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
 body{margin:0;font-family:system-ui,"Microsoft YaHei",sans-serif;background:#0f1117;color:#e6e6e6}
 header{padding:10px 16px;background:#171a23;border-bottom:1px solid #262b36;display:flex;gap:8px;align-items:center}
 header b{font-size:16px;margin-right:10px}
 .tab{padding:6px 14px;border-radius:6px;cursor:pointer;color:#aab}
 .tab.on{background:#2d344a;color:#fff}
 #view{padding:0}
 #net{height:calc(100vh - 52px)}
 .pane{display:none;height:calc(100vh - 52px)}
 .pane.on{display:block}
 .split{display:flex;height:100%}
 .list{width:280px;border-right:1px solid #262b36;overflow:auto}
 .list div{padding:9px 12px;border-bottom:1px solid #1c212c;cursor:pointer;font-size:13px}
 .list div:hover{background:#1c2230}
 .doc{flex:1;overflow:auto;padding:24px 32px;line-height:1.7}
 .doc h1,.doc h2,.doc h3{color:#fff} .doc table{border-collapse:collapse} .doc td,.doc th{border:1px solid #333;padding:4px 8px}
 .cards{padding:16px;overflow:auto;height:100%}
 .card{display:inline-block;width:300px;vertical-align:top;margin:8px;padding:12px;background:#171a23;border:1px solid #262b36;border-radius:8px}
 .badge{font-size:11px;padding:2px 7px;border-radius:10px;color:#fff}
 .legend{margin-left:auto;font-size:12px;color:#889}
 .legend i{display:inline-block;width:10px;height:10px;border-radius:50%;margin:0 3px 0 10px}
</style></head><body>
<header>
 <b>📖 小说创作看板</b>
 <div class="tab on" data-p="net">关系图谱</div>
 <div class="tab" data-p="ent">实体清单</div>
 <div class="tab" data-p="fore">伏笔债务</div>
 <div class="tab" data-p="state">角色状态</div>
 <div class="tab" data-p="issue">审计</div>
 <div class="tab" data-p="quality">质量债务</div>
 <div class="tab" data-p="relint">关系与交互</div>
 <div class="tab" data-p="opinion">世界舆情</div>
 <div class="tab" data-p="sim">群演报告</div>
 <div class="tab" data-p="council">议事记录</div>
 <div class="tab" data-p="chapter">章节</div>
 <span class="legend"><i style="background:#4f8cff"></i>人物<i style="background:#ff7a59"></i>势力<i style="background:#37c98b"></i>地点｜绿边=亲 红边=敌</span>
</header>
<div id="view">
 <div class="pane on" id="p-net"><div id="net"></div></div>
 <div class="pane" id="p-ent"><div class="cards" id="entcards"></div></div>
 <div class="pane" id="p-fore"><div class="cards" id="forecards"></div></div>
 <div class="pane" id="p-state"><div class="split"><div class="list" id="state-list"></div><div class="doc" id="state-doc">← 选一个实体</div></div></div>
 <div class="pane" id="p-issue"><div class="split"><div class="list" id="issue-list"></div><div class="doc" id="issue-doc">← 选一份审计报告</div></div></div>
 <div class="pane" id="p-quality"><div class="cards" id="qualitycards"></div></div>
 <div class="pane" id="p-relint"><div class="split">
   <div class="doc" id="rel-doc" style="flex:1;border-right:1px solid #262b36"><h3>🔗 关系演变（含时间态）</h3><div id="reltl"></div></div>
   <div class="doc" id="int-doc" style="flex:1"><h3>💬 交互时间线（防走形）</h3><div id="inttl"></div></div>
 </div></div>
 <div class="pane" id="p-opinion"><div class="cards" id="opinioncards"></div></div>
 <div class="pane" id="p-sim"><div class="split"><div class="list" id="sim-list"></div>
   <div class="doc" id="sim-doc">
     <div id="sim-charts" style="display:none">
       <h3>📈 立场随轮次变化（涌现）</h3>
       <div style="background:#11151f;padding:10px;border-radius:8px;max-width:760px"><canvas id="stanceChart" height="120"></canvas></div>
       <h3 style="margin-top:18px">🎭 每轮行动分布</h3>
       <div style="background:#11151f;padding:10px;border-radius:8px;max-width:760px"><canvas id="actionChart" height="140"></canvas></div>
       <h3 style="margin-top:18px">🗣️ 谣言传播样本（逐轮）</h3>
       <div id="rumorFlow" style="font-size:13px"></div>
       <h3 style="margin-top:18px">📄 完整涌现报告</h3>
     </div>
     <div id="sim-report">← 选一份报告</div>
   </div></div></div>
 <div class="pane" id="p-council"><div class="split"><div class="list" id="council-list"></div><div class="doc" id="council-doc">← 选一份记录</div></div></div>
 <div class="pane" id="p-chapter"><div class="split"><div class="list" id="chapter-list"></div><div class="doc" id="chapter-doc">← 选一章</div></div></div>
</div>
<script>
const tabs=document.querySelectorAll('.tab');
tabs.forEach(t=>t.onclick=()=>{
  tabs.forEach(x=>x.classList.remove('on'));t.classList.add('on');
  document.querySelectorAll('.pane').forEach(p=>p.classList.remove('on'));
  document.getElementById('p-'+t.dataset.p).classList.add('on');
});
// 关系图
fetch('/api/graph').then(r=>r.json()).then(d=>{
  if(!d.nodes.length){document.getElementById('net').innerHTML='<p style=padding:20px>图谱为空，先跑 <code>nv kg build</code></p>';return;}
  new vis.Network(document.getElementById('net'),
    {nodes:new vis.DataSet(d.nodes),edges:new vis.DataSet(d.edges)},
    {nodes:{shape:'dot',size:16,font:{color:'#eee'}},edges:{font:{color:'#99a',size:10,strokeWidth:0},smooth:{type:'continuous'}},
     physics:{stabilization:true,barnesHut:{gravitationalConstant:-9000,springLength:140}}});
});
// 实体清单
fetch('/api/entities').then(r=>r.json()).then(rows=>{
  const c={'人物':'#4f8cff','势力':'#ff7a59','地点':'#37c98b'};
  document.getElementById('entcards').innerHTML=rows.map(e=>
   `<div class=card><span class=badge style="background:${c[e.type]||'#888'}">${e.type}</span>
    <b style="margin-left:6px">${e.name}</b>
    ${e.faction?`<div style=color:#889;font-size:12px>势力：${e.faction}</div>`:''}
    ${e.aliases?`<div style=color:#778;font-size:11px>别名：${e.aliases}</div>`:''}
    <div style=margin-top:6px;font-size:13px>${e.summary||''}</div></div>`).join('');
});
// 文件列表通用
function loadList(kind,listId,docId){
  fetch('/api/files?kind='+kind).then(r=>r.json()).then(fs=>{
    const el=document.getElementById(listId);
    if(!fs.length){el.innerHTML='<div style=color:#667>（暂无）</div>';return;}
    el.innerHTML=fs.map(f=>`<div data-path="${encodeURIComponent(f.path)}">${f.name}</div>`).join('');
    el.querySelectorAll('div[data-path]').forEach(d=>d.onclick=()=>{
      fetch('/api/file?path='+d.dataset.path).then(r=>r.text()).then(t=>{
        document.getElementById(docId).innerHTML=marked.parse(t);});
    });
  });
}
loadList('council','council-list','council-doc');
loadList('chapter','chapter-list','chapter-doc');

// 伏笔债务
const RISKC={overdue:'#e0533d',warming:'#f5c542',active:'#4f8cff',paid:'#37c98b'};
const RISKN={overdue:'逾期',warming:'临近',active:'未收',paid:'已收'};
fetch('/api/foreshadow').then(r=>r.json()).then(d=>{
  const s=d.stat;
  const bar=`<div style="padding:12px 16px;font-size:14px">当前进度 <b>第${d.now}章</b>
    <span class=badge style="background:#e0533d">逾期 ${s.overdue||0}</span>
    <span class=badge style="background:#f5c542;color:#000">临近 ${s.warming||0}</span>
    <span class=badge style="background:#4f8cff">未收 ${s.active||0}</span>
    <span class=badge style="background:#37c98b">已收 ${s.paid||0}</span></div>`;
  document.getElementById('forecards').innerHTML=bar+d.rows.map(f=>
    `<div class=card style="border-left:4px solid ${RISKC[f.risk]}">
      <span class=badge style="background:${RISKC[f.risk]};color:${f.risk=='warming'?'#000':'#fff'}">${RISKN[f.risk]}</span>
      <b style="margin-left:6px">${f.id}</b>
      <div style="margin-top:6px;font-size:13px">${f.content}</div>
      <div style="color:#889;font-size:12px;margin-top:6px">埋:${f.plant}　预计收:${f.expect}　状态:${f.status}</div>
      ${f.note?`<div style="color:#778;font-size:11px;margin-top:4px">${f.note}</div>`:''}</div>`).join('');
});
// 角色状态
fetch('/api/state').then(r=>r.json()).then(rows=>{
  const el=document.getElementById('state-list');
  if(!rows.length){el.innerHTML='<div style=color:#667>（未分片，跑 nv ledger shard）</div>';return;}
  el.innerHTML=rows.map(f=>`<div data-path="${encodeURIComponent(f.path)}"><b>${f.name}</b><div style=color:#778;font-size:11px>${f.summary}</div></div>`).join('');
  el.querySelectorAll('div[data-path]').forEach(d=>d.onclick=()=>{
    fetch('/api/file?path='+d.dataset.path).then(r=>r.text()).then(t=>{
      document.getElementById('state-doc').innerHTML=marked.parse(t);});
  });
});
// 审计报告
fetch('/api/issues').then(r=>r.json()).then(rows=>{
  const el=document.getElementById('issue-list');
  if(!rows.length){el.innerHTML='<div style=color:#667>（暂无，跑 nv audit）</div>';return;}
  el.innerHTML=rows.map(f=>`<div data-path="${encodeURIComponent(f.path)}">${f.name}
     <div style=margin-top:3px>
       <span class=badge style="background:#e0533d">${f.critical}</span>
       <span class=badge style="background:#f5c542;color:#000">${f.major}</span>
       <span class=badge style="background:#888">${f.minor}</span></div></div>`).join('');
  el.querySelectorAll('div[data-path]').forEach(d=>d.onclick=()=>{
    fetch('/api/file?path='+d.dataset.path).then(r=>r.text()).then(t=>{
      document.getElementById('issue-doc').innerHTML=marked.parse(t);});
  });
});
// 关系演变 + 交互时间线
fetch('/api/relations').then(r=>r.json()).then(rows=>{
  const el=document.getElementById('reltl');
  if(!rows.length){el.innerHTML='<p style=color:#889>kg 暂无关系。跑 <code>nv kg build</code>。</p>';return;}
  const col=s=>s>0?'#37c98b':(s<0?'#e0533d':'#888');
  el.innerHTML=rows.map(r=>{
    const span=r.timed?`<span style="color:#c98bff">[第${r.from}-${r.to==9999?'∞':r.to}章]</span>`:'<span style=color:#667>[全程]</span>';
    return `<div style="padding:6px 0;border-bottom:1px solid #1c212c;font-size:13px">
      <b>${r.src}</b> <span style="color:${col(r.strength)}">—[${r.type} ${r.strength>0?'+':''}${r.strength}]→</span> <b>${r.dst}</b> ${span}
      ${r.note?`<div style=color:#889;font-size:12px>${r.note}</div>`:''}</div>`;}).join('');
});
fetch('/api/interactions').then(r=>r.json()).then(rows=>{
  const el=document.getElementById('inttl');
  if(!rows.length){el.innerHTML='<p style=color:#889>交互记录账本暂无。写后 <code>nv apply N --accept interaction</code> 累积。</p>';return;}
  el.innerHTML=rows.map(r=>`<div style="padding:6px 0;border-bottom:1px solid #1c212c;font-size:13px">
      <span class=badge style="background:#2d344a">第${r.chapter}章</span> <b>${r.a}</b> ↔ <b>${r.b}</b>
      <div style="margin-top:3px">${r.summary}</div>
      ${r.leftover&&!['-','—','无'].includes(r.leftover)?`<div style="color:#f5c542;font-size:12px;margin-top:2px">遗留：${r.leftover}</div>`:''}</div>`).join('');
});
// 质量债务（结构化 issue + 生命周期，来自 novel_index.db）
const SEVC={critical:'#e0533d',major:'#f5c542',minor:'#888'};
const STN={open:'未处理',accepted:'已认领',fixed:'已修',ignored:'忽略'};
const STC={open:'#4f8cff',accepted:'#c98bff',fixed:'#37c98b',ignored:'#667'};
fetch('/api/quality').then(r=>r.json()).then(d=>{
  const el=document.getElementById('qualitycards');
  if(!d.ready){el.innerHTML='<p style=padding:20px;color:#889>索引库未建。跑 <code>nv index</code> 再 <code>nv issues ingest --at &lt;章&gt;</code>。</p>';return;}
  if(!d.rows.length){el.innerHTML='<p style=padding:20px;color:#37c98b>✅ 暂无质量债务。</p>';return;}
  const s=d.stat;
  const bar=`<div style="padding:12px 16px;font-size:14px">
    <span class=badge style="background:#4f8cff">未处理 ${s.open||0}</span>
    <span class=badge style="background:#c98bff">已认领 ${s.accepted||0}</span>
    <span class=badge style="background:#37c98b">已修 ${s.fixed||0}</span>
    <span class=badge style="background:#667">忽略 ${s.ignored||0}</span>
    　未关闭中：<span class=badge style="background:#e0533d">critical ${s.critical||0}</span>
    <span class=badge style="background:#f5c542;color:#000">major ${s.major||0}</span>
    <span class=badge style="background:#888">minor ${s.minor||0}</span>
    <div style="color:#778;font-size:12px;margin-top:6px">改状态：<code>nv issues set &lt;id&gt; --status accepted|fixed|ignored</code></div></div>`;
  el.innerHTML=bar+d.rows.map(f=>
    `<div class=card style="width:340px;border-left:4px solid ${SEVC[f.severity]||'#888'};opacity:${f.status=='fixed'||f.status=='ignored'?0.5:1}">
      <span class=badge style="background:${STC[f.status]}">${STN[f.status]||f.status}</span>
      <span class=badge style="background:${SEVC[f.severity]||'#888'};color:${f.severity=='major'?'#000':'#fff'}">${f.severity}</span>
      <span style="color:#889;font-size:12px"> #${f.id} · ${f.dimension}${f.chapter?' · 第'+f.chapter+'章':''}</span>
      <div style="margin-top:6px;font-size:13px"><b>${f.location||''}</b> ${f.problem||''}</div>
      ${f.suggestion?`<div style="color:#9aa;font-size:12px;margin-top:5px">改法：${f.suggestion}</div>`:''}
    </div>`).join('');
});
// 世界舆情
fetch('/api/opinion').then(r=>r.json()).then(d=>{
  const el=document.getElementById('opinioncards');
  if(!d.locations.length){el.innerHTML='<p style=padding:20px;color:#889>暂无舆情。跑 <code>nv sim --persist --location 落枫镇</code> 沉淀社会节点。</p>';return;}
  const bar=v=>{const p=Math.round((v+2)/4*100);const col=v>0?'#37c98b':(v<0?'#e0533d':'#888');
    return `<div style="background:#222;border-radius:4px;height:8px;margin:3px 0"><div style="width:${p}%;background:${col};height:8px;border-radius:4px"></div></div>`;};
  el.innerHTML=d.locations.map(L=>
    `<div class=card style="width:340px">
      <b>🏘️ ${L.location}</b> <span style=color:#889;font-size:12px>(${L.n}人)</span>
      <div style="font-size:12px;margin-top:8px">对帝国信任 ${L.empire_trust>0?'+':''}${L.empire_trust}</div>${bar(L.empire_trust)}
      <div style="font-size:12px">对魔法使态度 ${L.magic_view>0?'+':''}${L.magic_view}</div>${bar(L.magic_view)}
      <div style="font-size:12px;color:#889;margin-top:6px">情绪：${Object.entries(L.moods).map(([k,v])=>k+'×'+v).join('　')}</div>
      ${L.rumors.length?`<div style="font-size:12px;margin-top:6px">在传谣言：<ul style=margin:4px 0>${L.rumors.map(x=>'<li>'+x+'</li>').join('')}</ul></div>`:''}
    </div>`).join('');
});

// 群演：列表 + 图表 + 报告
let stanceC=null, actionC=null;
const PAL=['#4f8cff','#ff7a59','#37c98b','#e0533d','#c98bff','#f5c542','#42d4f5','#f58cba','#9aa0a6','#7bd88f'];
fetch('/api/files?kind=sim').then(r=>r.json()).then(fs=>{
  const el=document.getElementById('sim-list');
  if(!fs.length){el.innerHTML='<div style=color:#667>（暂无，跑 nv sim）</div>';return;}
  el.innerHTML=fs.map(f=>`<div data-dir="${f.dir}" data-path="${encodeURIComponent(f.path)}">${f.name}</div>`).join('');
  el.querySelectorAll('div[data-dir]').forEach(d=>d.onclick=()=>{
    document.getElementById('sim-charts').style.display='block';
    fetch('/api/file?path='+d.dataset.path).then(r=>r.text()).then(t=>{
      document.getElementById('sim-report').innerHTML=marked.parse(t);});
    fetch('/api/sim?dir='+encodeURIComponent(d.dataset.dir)).then(r=>r.json()).then(s=>drawSim(s));
  });
});
function drawSim(s){
  if(stanceC)stanceC.destroy(); if(actionC)actionC.destroy();
  const labels=s.rounds.map(x=>'第'+x+'轮');
  stanceC=new Chart(document.getElementById('stanceChart'),{type:'line',
    data:{labels,datasets:[
      {label:'对帝国信任(均值)',data:s.empire_trust,borderColor:'#4f8cff',tension:.3},
      {label:'对魔法使态度(均值)',data:s.magic_view,borderColor:'#37c98b',tension:.3}]},
    options:{scales:{y:{min:-2,max:2,grid:{color:'#222'}},x:{grid:{color:'#222'}}},plugins:{legend:{labels:{color:'#ccc'}}}}});
  const keys=s.action_keys;
  const ds=keys.map((k,i)=>({label:k,data:s.actions.map(a=>a[k]||0),backgroundColor:PAL[i%PAL.length]}));
  actionC=new Chart(document.getElementById('actionChart'),{type:'bar',
    data:{labels,datasets:ds},
    options:{scales:{x:{stacked:true,grid:{color:'#222'}},y:{stacked:true,grid:{color:'#222'}}},plugins:{legend:{labels:{color:'#ccc'}}}}});
  document.getElementById('rumorFlow').innerHTML=s.rumors.map(r=>
    `<div style="margin:6px 0;padding:8px;background:#11151f;border-left:3px solid #4f8cff;border-radius:4px">
      <b>第${r.round}轮</b><ul style="margin:4px 0">${r.items.map(x=>'<li>'+x+'</li>').join('')}</ul></div>`).join('');
}
</script></body></html>"""

if __name__ == "__main__":
    print("📖 看板启动：http://localhost:8770　(Ctrl+C 停止)")
    app.run(host="127.0.0.1", port=8770, debug=False)

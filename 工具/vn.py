# -*- coding: utf-8 -*-
"""
VN 分支模式 (vn.py) —— `nv vn`，galgame/视觉小说剧本子系统
============================================================
线性章节脊椎（第NNN章·单调递增·唯一·连续）不适合 galgame：gal 是一张
「共通线 → 分歧点 → 各角色线 → 多结局」的 DAG（有向图）。本模块在 `剧本/` 下另起
一条 DAG 脊椎，与老书的线性章节互不污染，命名空间独立（nv vn …）。

设计：**场景文件即唯一真相源**，路线图/可达性/flag 关系全部从场景扫描派生，不双维护。

场景文件：`剧本/<路线>/<ID>-<可读标题>.md`
  - 路线目录：共通线 / <女主>线 / 结局 （目录名即"路线"）
  - 文件名：`<ID>-<标题>.md`，ID = 第一个 '-' 前的 token（如 01、true莱、bad慧）
  - 场景全局 ID = `<路线>/<ID>`（如 共通线/01、莱线/03、结局/true莱）

正文方言（行驱动·便于 txt 直接读写）：
  @bg 学院正门/朝        演出标记（bg/bgm/se/cg/立绘…），原样保留、导出时渲染
  旁白直接成行            非指令行 = 旁白
  莱（微笑）：你来啦      `角色（表情）：台词` 或 `角色：台词`（全/半角冒号皆可）
  * 选择：放学后去哪      选择块头（`*` 开头）
    - 去找莱 -> 好感.莱 +10 -> goto 莱线/01    选项：文本 [-> 效果…] -> goto 目标
    - 去找慧 -> 好感.慧 +10 -> goto 慧线/01
  ? 好感.莱 >= 80 -> goto 结局/true莱           条件跳转
  -> goto 共通线/02                              无条件顺序跳转
  @end                                          显式终止（结局场景可省略 goto）

子命令：
  new   [--dir D --heroines 莱,慧] 脚手架：共通线/各线/结局 + flag账本 + 节拍覆盖（无LLM·秒级）
  graph 渲染并校验 DAG（路线/场景/边/起点/结局），文本树
  validate VN 版校验：悬空goto / 孤儿场景 / 结局不可达 / 选项缺目标 / 死锁 / flag set↔check
  route <路线>  该线场景清单 + 沿线好感/flag 变化（工作台）
  export [--format web|txt|both] 编译成可点的网页阅读器 + 可读txt（落 <书名>剧本/）

用法：
  uv run 工具/vn.py new --heroines 莱,慧 --dir H:/小说/新书-恋
  uv run 工具/vn.py validate
  uv run 工具/vn.py export --format both
"""
import argparse, glob, html, json, os, re, sys
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402
import genre as genrelib  # noqa: E402
import tropes as tropeslib  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = nvlib.project()
SCRIPT_DIR = os.path.join(ROOT, "剧本")
COMMON_ROUTE = "共通线"
ENDING_ROUTE = "结局"
SETTINGS_DIR = os.path.join(HERE, "gal背景")   # galgame 背景层（世界设定，与形式正交）
DEFAULT_SETTING = "日漫校园"


def available_settings():
    if not os.path.isdir(SETTINGS_DIR):
        return []
    return sorted(re.sub(r"\.md$", "", f) for f in os.listdir(SETTINGS_DIR) if f.endswith(".md"))


def load_setting(name):
    """读 工具/gal背景/<name>.md → (名, 文本)。找不到回退默认/空。"""
    name = (name or DEFAULT_SETTING).strip()
    p = os.path.join(SETTINGS_DIR, f"{name}.md")
    if not os.path.exists(p):
        dp = os.path.join(SETTINGS_DIR, f"{DEFAULT_SETTING}.md")
        if os.path.exists(dp):
            return DEFAULT_SETTING, open(dp, encoding="utf-8").read()
        return name, ""
    return name, open(p, encoding="utf-8").read()

# 行类型正则
RE_DIRECTIVE = re.compile(r"^@(\w+)\s*(.*)$")
RE_CHOICE = re.compile(r"^\*\s*(.*)$")
RE_OPTION = re.compile(r"^\s*[-•]\s*(.+)$")
RE_COND = re.compile(r"^\?\s*(.+)$")
RE_GOTO_LINE = re.compile(r"^\s*(?:->|=>|goto|跳转)\s*(.+)$", re.I)
RE_DIALOGUE = re.compile(r"^([^@\-\*\?：:][^：:]{0,20})（?([^（）]*)）?\s*[：:]\s*(.*)$")
RE_AFFECT = re.compile(r"好感\.([^\s+\-]+)\s*([+\-]\s*\d+)")
RE_FLAGSET = re.compile(r"(?:flag\.([^\s=]+)\s*=\s*(\S+)|set\s+([^\s=]+)(?:\s*=\s*(\S+))?)")
RE_COND_AFFECT = re.compile(r"好感\.([^\s><=]+)\s*(>=|<=|==|>|<)\s*(\d+)")
RE_COND_FLAG = re.compile(r"flag\.([^\s><=]+)\s*(?:==|=)\s*(\S+)")
RE_GOTO_TARGET = re.compile(r"(?:->|=>|goto|跳转)\s*([^\s]+)", re.I)
# 数值变量名（各游戏类型：恋爱好感/侦探线索/恐怖理智…）
NUMVARS = "好感|线索|理智|信任|证据|进度|属性"
# 场景级即时效果（独立成行，进入场景即生效）：<变量>.X +N / flag.Y = Z / set Z
RE_FX_LINE = re.compile(r"^\s*((?:" + NUMVARS + r")\.[^\s+\-]+\s*[+\-]\s*\d+|flag\.[^\s=]+\s*=\s*\S+|set\s+\S+)\s*$")


# ---------------- 扫描 & 解析 ----------------
def scene_id(route, fname):
    stem = re.sub(r"\.md$", "", fname)
    tok = re.split(r"[-—\s]", stem, 1)[0]
    return f"{route}/{tok}", tok


def parse_frontmatter(text):
    m = re.match(r"\s*---\s*\n(.*?)\n---", text, re.S)
    fm = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line or "：" in line:
                k, v = re.split(r"[:：]", line, 1)
                fm[k.strip()] = v.strip()
    return fm


def body_of(text):
    m = re.match(r"\s*---\s*\n.*?\n---\s*\n?(.*)$", text, re.S)
    return m.group(1) if m else text


def split_effects(rhs):
    """把 '文本 -> 效果 -> goto X' 拆成 (文本, [效果...], goto目标or None)。"""
    parts = [p.strip() for p in re.split(r"->|=>", rhs)]
    text = parts[0]
    effects, goto = [], None
    for seg in parts[1:]:
        mg = re.match(r"(?:goto|跳转)\s*(.+)$", seg, re.I)
        if mg:
            goto = mg.group(1).strip()
        elif seg:
            effects.append(seg)
    return text, effects, goto


def resolve_target(tgt, route, ids):
    """目标字符串 → 规范场景ID。支持 '莱线/01'、'结局/x'、同线裸号 '02'。"""
    tgt = tgt.strip()
    if "/" in tgt:
        return tgt
    cand = f"{route}/{tgt}"
    return cand if cand in ids or True else tgt  # 同线裸号补路线


def parse_scene(route, path, ids_hint=None):
    text = open(path, encoding="utf-8").read()
    fm = parse_frontmatter(text)
    sid, tok = scene_id(route, os.path.basename(path))
    if fm.get("场景"):
        sid = fm["场景"].strip()
    sc = {"id": sid, "route": route, "tok": tok, "path": path,
          "title": fm.get("标题", tok), "fm": fm,
          "lines": [], "edges": [], "choices": [], "directives": [], "fx": [],
          "affect_set": [], "flag_set": [], "affect_check": [], "flag_check": [],
          "is_end": route == ENDING_ROUTE, "explicit_end": False}
    body = body_of(text)
    in_choice = None
    for raw in body.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        md = RE_DIRECTIVE.match(line)
        if md:
            key, arg = md.group(1), md.group(2).strip()
            sc["directives"].append({"key": key, "arg": arg})
            sc["lines"].append({"t": "dir", "key": key, "arg": arg})
            if key.lower() in ("end", "ending", "终", "结束"):
                sc["explicit_end"] = True
            in_choice = None
            continue
        mc = RE_CHOICE.match(line)
        if mc:
            in_choice = {"prompt": mc.group(1).strip(), "options": []}
            sc["choices"].append(in_choice)
            sc["lines"].append({"t": "choice", "ref": in_choice})
            continue
        mo = RE_OPTION.match(line)
        if mo and in_choice is not None:
            otext, effects, goto = split_effects(mo.group(1))
            opt = {"text": otext, "effects": effects, "goto": goto}
            in_choice["options"].append(opt)
            _collect_effects(sc, effects)
            if goto:
                sc["edges"].append({"to": goto, "via": "choice", "label": otext})
            continue
        in_choice = None
        mfx = RE_FX_LINE.match(line)
        if mfx:
            eff = mfx.group(1).strip()
            sc["fx"].append(eff)
            _collect_effects(sc, [eff])
            sc["lines"].append({"t": "fx", "eff": eff})
            continue
        mq = RE_COND.match(line)
        if mq:
            cond, effects, goto = split_effects(mq.group(1))
            _collect_cond(sc, cond)
            _collect_effects(sc, effects)
            if goto:
                sc["edges"].append({"to": goto, "via": "cond", "label": cond})
            sc["lines"].append({"t": "cond", "cond": cond, "goto": goto})
            continue
        mgl = RE_GOTO_LINE.match(line)
        if mgl:
            tgt = mgl.group(1).strip()
            tgt = re.sub(r"^(?:goto|跳转)\s*", "", tgt, flags=re.I).strip()
            sc["edges"].append({"to": tgt, "via": "seq", "label": ""})
            sc["lines"].append({"t": "goto", "goto": tgt})
            continue
        mdl = RE_DIALOGUE.match(line)
        if mdl and mdl.group(1).strip():
            sc["lines"].append({"t": "say", "who": mdl.group(1).strip(),
                                "emo": mdl.group(2).strip(), "text": mdl.group(3).strip()})
            continue
        sc["lines"].append({"t": "narr", "text": line.strip()})
    # 清理：没有任何选项的 `*` 行 → 还原为旁白（防 LLM 的 *强调*/*动作* 被误判成选择）
    if any(not c["options"] for c in sc["choices"]):
        sc["choices"] = [c for c in sc["choices"] if c["options"]]
        fixed = []
        for ln in sc["lines"]:
            if ln["t"] == "choice" and not ln["ref"]["options"]:
                t = ln["ref"]["prompt"].strip().strip("*").strip()
                if t:
                    md2 = RE_DIALOGUE.match(t)   # LLM 给对白误加了 `*` 前缀 → 还原成对白而非降级旁白
                    if md2 and md2.group(1).strip() and md2.group(3).strip():
                        fixed.append({"t": "say", "who": md2.group(1).strip(),
                                      "emo": md2.group(2).strip(), "text": md2.group(3).strip()})
                    else:
                        fixed.append({"t": "narr", "text": t})
            else:
                fixed.append(ln)
        sc["lines"] = fixed
    return sc


def _collect_effects(sc, effects):
    for e in effects:
        for m in RE_AFFECT.finditer(e):
            sc["affect_set"].append((m.group(1), re.sub(r"\s+", "", m.group(2))))
        for m in RE_FLAGSET.finditer(e):
            name = m.group(1) or m.group(3)
            if name:
                sc["flag_set"].append(name)


def _collect_cond(sc, cond):
    for m in RE_COND_AFFECT.finditer(cond):
        sc["affect_check"].append(m.group(1))
    for m in RE_COND_FLAG.finditer(cond):
        sc["flag_check"].append(m.group(1))


def scan():
    """扫 剧本/ 下所有路线场景，返回 (scenes列表, id→scene, routes有序)。"""
    scenes, routes = [], []
    if not os.path.isdir(SCRIPT_DIR):
        return scenes, {}, routes
    for route in sorted(os.listdir(SCRIPT_DIR)):
        rdir = os.path.join(SCRIPT_DIR, route)
        if not os.path.isdir(rdir) or route.startswith(".") or route.startswith("_"):
            continue
        routes.append(route)
        for p in sorted(glob.glob(os.path.join(rdir, "*.md"))):
            scenes.append(parse_scene(route, p))
    by_id = {}
    for s in scenes:
        by_id.setdefault(s["id"], []).append(s)
    flat = {k: v[0] for k, v in by_id.items()}
    # 补全同线裸号目标
    for s in scenes:
        for e in s["edges"]:
            e["to"] = norm_target(e["to"], s["route"], flat)
    return scenes, flat, routes


def norm_target(tgt, route, ids):
    tgt = tgt.strip()
    if tgt in ids:
        return tgt
    if "/" not in tgt:
        cand = f"{route}/{tgt}"
        if cand in ids:
            return cand
        return cand
    return tgt


ENTRY_ROUTES = ["共通线", "序章", "序", "案发", "开端"]   # 各游戏类型的入口路线名


def start_id(scenes, ids):
    s = nvlib.pconf("vn", "start", None)
    if s and s in ids:
        return s
    for entry in ENTRY_ROUTES:
        cands = sorted([sc["id"] for sc in scenes if sc["route"] == entry])
        if cands:
            return cands[0]
    return sorted(ids)[0] if ids else (scenes[0]["id"] if scenes else None)


def reachable(start, ids):
    seen, q = set(), deque([start] if start else [])
    while q:
        n = q.popleft()
        if n in seen or n not in ids:
            continue
        seen.add(n)
        for e in ids[n]["edges"]:
            if e["to"] in ids and e["to"] not in seen:
                q.append(e["to"])
    return seen


# ---------------- graph ----------------
def cmd_graph(_):
    scenes, ids, routes = scan()
    if not scenes:
        print(f"剧本/ 下还没有场景。先 nv vn new 脚手架。"); return
    start = start_id(scenes, ids)
    seen = reachable(start, ids)
    print(f"# VN 路线图 · {len(scenes)} 场景 / {len(routes)} 路线　起点：{start}\n")
    by_route = defaultdict(list)
    for s in scenes:
        by_route[s["route"]].append(s)
    for route in routes:
        tag = "（结局）" if route == ENDING_ROUTE else ("（共通）" if route == COMMON_ROUTE else "")
        print(f"■ {route}{tag}")
        for s in sorted(by_route[route], key=lambda x: x["tok"]):
            mark = "" if s["id"] in seen else "  ⚠不可达"
            outs = "、".join(f"{e['label'] or e['via']}→{e['to']}" for e in s["edges"]) or ("[END]" if s["is_end"] or s["explicit_end"] else "⚠无出口")
            print(f"   {s['id']}  〔{s['title']}〕{mark}")
            print(f"        ⇒ {outs}")
        print()
    ends = [s for s in scenes if s["is_end"] or s["explicit_end"]]
    print(f"结局数：{len(ends)}（{', '.join(e['id'] for e in ends) or '无'}）")
    print(f"可达场景：{len(seen)}/{len(scenes)}")


# ---------------- validate ----------------
def vissue(sev, loc, problem, suggestion, evidence=""):
    return {"severity": sev, "dimension": "vn", "location": loc,
            "problem": problem, "evidence": evidence, "suggestion": suggestion}


def check(at=None):
    scenes, ids, routes = scan()
    out = []
    if not scenes:
        return out
    start = start_id(scenes, ids)
    # 1) 重复场景ID
    seen_ids = defaultdict(list)
    for s in scenes:
        seen_ids[s["id"]].append(os.path.basename(s["path"]))
    for sid, files in seen_ids.items():
        if len(files) > 1:
            out.append(vissue("critical", sid, f"场景ID重复：{files}",
                              "改文件名前缀或 frontmatter `场景:` 使ID唯一"))
    # 2) 悬空 goto
    for s in scenes:
        for e in s["edges"]:
            if e["to"] not in ids:
                out.append(vissue("critical", s["id"],
                                  f"跳转目标不存在：{e['to']}（来自{e['via']}「{e['label']}」）",
                                  "建对应场景文件，或修正目标ID"))
    # 3) 孤儿场景（从起点不可达）
    seen = reachable(start, ids)
    for s in scenes:
        if s["id"] not in seen and s["id"] != start:
            out.append(vissue("major", s["id"], "场景从起点不可达（孤儿）",
                              "从某场景 goto/选项指向它，或并入主线；起点为 " + str(start)))
    # 4) 死锁：非结局且无出口
    for s in scenes:
        has_out = bool(s["edges"])
        if not has_out and not (s["is_end"] or s["explicit_end"]):
            out.append(vissue("major", s["id"], "非结局场景无任何出口（死锁/soft-lock）",
                              "补 `-> goto 目标`，或若是结局标 `@end` / 放入 结局/ 目录"))
    # 5) 选项缺 goto
    for s in scenes:
        for ch in s["choices"]:
            for opt in ch["options"]:
                if not opt["goto"]:
                    out.append(vissue("minor", s["id"],
                                      f"选项「{opt['text']}」无 goto 目标",
                                      "在该选项行补 `-> goto 路线/编号`"))
    # 6) 结局可达性
    ends = [s for s in scenes if s["is_end"] or s["explicit_end"]]
    if not ends:
        out.append(vissue("major", "结局/", "未发现任何结局场景",
                          "在 剧本/结局/ 下建结局场景，或在终止场景标 `@end`"))
    for e in ends:
        if e["id"] not in seen:
            out.append(vissue("major", e["id"], "结局不可达：没有任何路径能到达",
                              "检查通向它的条件跳转/选项是否 goto 到此"))
    # 7) flag/好感 set↔check 一致性
    aff_set = set(a for s in scenes for a, _ in s["affect_set"])
    aff_chk = set(a for s in scenes for a in s["affect_check"])
    flg_set = set(f for s in scenes for f in s["flag_set"])
    flg_chk = set(f for s in scenes for f in s["flag_check"])
    for a in aff_set - aff_chk:
        out.append(vissue("minor", "好感." + a, f"好感「{a}」被加减却从未被任何条件判定",
                          "在结局/分歧门加 `? 好感." + a + " >= N -> goto …`，或删除无用增减"))
    for a in aff_chk - aff_set:
        out.append(vissue("major", "好感." + a, f"好感「{a}」被条件判定却从未被设置——该门永不/永远触发",
                          "在相关选项加 `-> 好感." + a + " +N`"))
    for f in flg_set - flg_chk:
        out.append(vissue("minor", "flag." + f, f"flag「{f}」被设置却从未被判定",
                          "在条件跳转用 `? flag." + f + " == true -> …`，或删除"))
    for f in flg_chk - flg_set:
        out.append(vissue("major", "flag." + f, f"flag「{f}」被判定却从未被设置",
                          "在相关选项/场景加 `-> flag." + f + " = true`"))
    # 读 bible 拿主角/女主名（供出场校对与结局串线检测；读不到则跳过这些维度，不误报）
    _proto, _heroes = "", []
    try:
        _b = json.load(open(os.path.join(ROOT, ".nv", "vn_bible.json"), encoding="utf-8"))
        _proto = (_b.get("protagonist") or {}).get("name", "")
        _heroes = [h.get("name") for h in _b.get("heroines", []) if h.get("name")]
    except Exception:
        pass
    # 8) frontmatter 出场人物 ↔ 正文实际出现（标了却没戏，如共通线/04 标江晚却无戏）
    for s in scenes:
        on = s["fm"].get("出场人物", "")
        names = on if isinstance(on, list) else [x.strip() for x in re.sub(r"[\[\]【】]", "", str(on)).split(",") if x.strip()]
        spoke = set(ln.get("who", "") for ln in s["lines"] if ln["t"] == "say")
        txt = " ".join(ln.get("text", "") for ln in s["lines"])
        for nm in names:
            if not nm or nm == _proto or nm in ("我", "主角"):
                continue
            if nm not in spoke and nm not in txt:
                out.append(vissue("minor", s["id"], f"出场人物标注「{nm}」但正文中无台词也未被提及",
                                  "让其真正出场，或从 frontmatter 出场人物里移除"))
    # 9) 同一路线内选项文本完全复用（假分歧/凑数选择）
    rc = defaultdict(dict)
    for s in scenes:
        for ch in s["choices"]:
            ts = tuple(sorted(o["text"] for o in ch["options"] if o["text"]))
            if len(ts) >= 2:
                if ts in rc[s["route"]]:
                    out.append(vissue("minor", s["id"], f"选项与 {rc[s['route']][ts]} 完全相同（同线重复选择，疑似凑数）",
                                      "让每个分歧情境特异、各有可信动机，别复用同一对选项", evidence="／".join(ts)))
                else:
                    rc[s["route"]][ts] = s["id"]
    # 10) 结局串线：结局里出现非本线女主（galgame）
    if _heroes:
        for s in scenes:
            if not (s["is_end"] or s["explicit_end"]):
                continue
            owner = next((h for h in _heroes if h and h in s["id"]), None)
            txt = (" ".join(ln.get("text", "") for ln in s["lines"]) + " "
                   + " ".join(ln.get("who", "") for ln in s["lines"] if ln["t"] == "say"))
            for h in _heroes:
                if h and h != owner and h in txt:
                    out.append(vissue("major" if owner else "minor", s["id"],
                                      f"结局出现非本线女主「{h}」" + (f"（本线应为 {owner}）" if owner else "（通用 Bad End 不应特指某女主）"),
                                      "结局只写该线女主；Bad End 只写主角独自一人"))
                    break
    return out


SEV_ICON = {"critical": "🔴", "major": "🟠", "minor": "🟡"}


def cmd_validate(args):
    issues = check()
    scenes, ids, routes = scan()
    if args.json:
        print(json.dumps(issues, ensure_ascii=False, indent=2)); return
    print("# VN 确定性校验（DAG·无LLM）\n")
    c = {"critical": 0, "major": 0, "minor": 0}
    for i in issues:
        c[i["severity"]] += 1
    print(f"**计数**：🔴 {c['critical']} ｜ 🟠 {c['major']} ｜ 🟡 {c['minor']}　"
          f"（场景 {len(scenes)} / 路线 {len(routes)}）\n")
    if not issues:
        print("✅ DAG 完整：无悬空跳转 / 孤儿场景 / 结局不可达 / flag失配。"); return
    for i in issues:
        print(f"- {SEV_ICON[i['severity']]} **[{i['severity']}]** {i['location']}")
        print(f"  - 问题：{i['problem']}")
        if i["evidence"]:
            print(f"  - 依据：{i['evidence']}")
        print(f"  - 改法：{i['suggestion']}")
    print("\n→ 看图：nv vn graph　｜　导出预览：nv vn export --format web")


# ---------------- route 工作台 ----------------
def cmd_route(args):
    scenes, ids, routes = scan()
    route = args.route
    rs = sorted([s for s in scenes if s["route"] == route], key=lambda x: x["tok"])
    if not rs:
        print(f"路线「{route}」下无场景。已有路线：{routes}"); return
    print(f"# 路线工作台 · {route}（{len(rs)} 场景）\n")
    aff = defaultdict(int)
    for s in rs:
        print(f"■ {s['id']} 〔{s['title']}〕")
        for a, d in s["affect_set"]:
            try:
                aff[a] += int(d.replace("+", ""))
            except Exception:
                pass
        if s["affect_set"]:
            print(f"   好感变化：{'，'.join(f'{a}{d}' for a,d in s['affect_set'])}")
        if s["flag_set"]:
            print(f"   置位 flag：{'、'.join(s['flag_set'])}")
        outs = "、".join(f"{e['label'] or e['via']}→{e['to']}" for e in s["edges"]) or ("[END]" if s["is_end"] or s["explicit_end"] else "⚠无出口")
        print(f"   ⇒ {outs}")
    print(f"\n沿线累计好感（仅本线增减，未计条件）：{dict(aff) or '无'}")
    print(f"→ 写前可对该线女主跑：nv interact brief <女主> ｜ nv recap <女主>")


# ---------------- export ----------------
def line_to_text(ln):
    t = ln["t"]
    if t == "dir":
        return f"〔{ln['key']}：{ln['arg']}〕"
    if t == "say":
        emo = f"（{ln['emo']}）" if ln["emo"] else ""
        return f"{ln['who']}{emo}：「{ln['text']}」"
    if t == "narr":
        return f"　　{ln['text']}"
    if t == "fx":
        return f"〔{ln['eff']}〕"
    if t == "choice":
        ch = ln["ref"]
        prm = ch["prompt"]
        prm = prm if prm.startswith("选择") else "选择：" + prm
        rows = [f"【{prm}】"]
        for o in ch["options"]:
            eff = ("｜" + "，".join(o["effects"])) if o["effects"] else ""
            rows.append(f"  ▸ {o['text']} → {o['goto'] or '?'}{eff}")
        return "\n".join(rows)
    if t == "cond":
        return f"【若 {ln['cond']} → {ln['goto']}】"
    if t == "goto":
        return f"【→ {ln['goto']}】"
    return ""


RE_PY_AFF = re.compile(r"好感\.([^\s+\-]+)\s*([+\-]\s*\d+)")
RE_PY_NUMVAR = re.compile(r"(线索|理智|信任|证据|进度|好感|属性)\.([^\s+\-]+)\s*([+\-]\s*\d+)")
RE_PY_COND = re.compile(r"(线索|理智|信任|证据|进度|好感|属性)\.([^\s><=]+)\s*(>=|<=|==|>|<)\s*(\d+)")


def _apply_eff(state, eff):
    for m in RE_PY_NUMVAR.finditer(eff):
        k = f"{m.group(1)}.{m.group(2)}"
        state[k] = state.get(k, 0) + int(m.group(3).replace(" ", ""))
    for m in re.finditer(r"flag\.([^\s=]+)\s*=\s*\S+|set\s+([^\s=]+)", eff):
        n = m.group(1) or m.group(2)
        if n:
            state["flag:" + n] = True


def _eval_cond(state, cond):
    m = RE_PY_COND.search(cond)
    if m:
        v = state.get(f"{m.group(1)}.{m.group(2)}", 0); n = int(m.group(4)); op = m.group(3)
        return {">=": v >= n, "<=": v <= n, ">": v > n, "<": v < n, "==": v == n}.get(op, True)
    mf = re.search(r"flag\.([^\s><=]+)", cond)
    if mf:
        return bool(state.get("flag:" + mf.group(1)))
    return True


def enumerate_storylines(scenes, ids, cap=160):
    """枚举所有玩家选择组合 → 每条完整可玩路径(start→结局)。条件门按累计数值确定性求值。"""
    start = start_id(scenes, ids)
    out, seenpaths = [], set()

    def walk(sid, state, path, choices, depth):
        if len(out) >= cap or depth > 400 or sid not in ids:
            return
        s = ids[sid]; state = dict(state)
        for e in s["fx"]:
            _apply_eff(state, e)
        path = path + [sid]
        if s["is_end"] or s["explicit_end"]:
            key = tuple(path)
            if key not in seenpaths:
                seenpaths.add(key)
                out.append({"path": path, "ending": sid, "choices": choices, "state": state})
            return
        ch = next((l["ref"] for l in s["lines"] if l["t"] == "choice" and l["ref"]["options"]), None)
        if ch:
            for o in ch["options"]:
                st2 = dict(state)
                for e in o.get("effects", []):
                    _apply_eff(st2, e)
                if o.get("goto"):
                    walk(o["goto"], st2, path, choices + [(sid, o["text"])], depth + 1)
            return
        nxt = None
        for l in s["lines"]:
            if l["t"] == "cond" and _eval_cond(state, l["cond"]):
                nxt = l["goto"]; break
            if l["t"] == "goto" and not nxt:
                nxt = l["goto"]
        if not nxt and s["edges"]:
            nxt = s["edges"][0]["to"]
        if nxt:
            walk(nxt, state, path, choices, depth + 1)
    walk(start, {}, [], [], 0)
    return out


def export_storylines(scenes, ids, outdir, title, cap=160):
    sd = os.path.join(outdir, "故事线")
    os.makedirs(sd, exist_ok=True)
    by = {s["id"]: s for s in scenes}
    sl = enumerate_storylines(scenes, ids, cap)
    combined = [f"《{title}》全部故事线（共 {len(sl)} 条完整可玩路径）\n"]
    for i, st in enumerate(sl, 1):
        endt = by[st["ending"]]["title"]
        cstr = " / ".join(c[1] for c in st["choices"]) or "无分支"
        nums = {k: v for k, v in st["state"].items() if not k.startswith("flag:")}
        head = f"# 故事线 {i}：{endt}\n【你的选择】{cstr}\n【终值】{nums or '—'}\n"
        body = []
        for sid in st["path"]:
            s = by[sid]
            body.append(f"\n—— {s['title']} ——")
            for ln in s["lines"]:
                if ln["t"] in ("choice", "cond", "goto", "fx"):
                    continue
                t = line_to_text(ln)
                if t:
                    body.append(t)
        block = head + "\n".join(body)
        safe = re.sub(r'[\\/:*?"<>|]', "_", f"{i:02d}-{endt}")[:40]
        open(os.path.join(sd, safe + ".txt"), "w", encoding="utf-8-sig").write(block + "\n")
        combined.append(block)
    open(os.path.join(sd, f"{title}-全部故事线.txt"), "w", encoding="utf-8-sig").write("\n\n".join(combined) + "\n")
    print(f"   ✓ 故事线 ×{len(sl)} → {sd}（每条完整路径一份 + 合订；含所选分支与终值）")
    return len(sl)


def _segment_script(text):
    """把作者上传的剧本/小说文本切成场景。优先按分隔符(=== / --- / # 标题 / 第N章 / 场景:)，
    否则按空行块，再否则按长度切。返回 [{title, body}]。"""
    text = text.replace("\r\n", "\n")
    delim = re.compile(r"^\s*(?:={3,}|-{3,}|\*{3,}|#{1,3}\s*(?P<a>.*)|场景\s*[:：]?\s*(?P<b>.*)|"
                       r"第\s*[0-9一二三四五六七八九十百零两]{1,6}\s*[章场幕节回幕]\s*(?P<c>.*))\s*$")
    segs, cur = [], {"title": "", "body": []}
    for ln in text.split("\n"):
        m = delim.match(ln)
        if m:
            if cur["body"] or cur["title"]:
                segs.append(cur)
            t = (m.group("a") or m.group("b") or m.group("c") or "").strip()
            cur = {"title": t, "body": []}
        else:
            cur["body"].append(ln)
    if cur["body"] or cur["title"]:
        segs.append(cur)
    if len(segs) <= 1:   # 没有分隔符 → 按 2+ 空行分块
        blocks = [b.strip() for b in re.split(r"\n\s*\n\s*\n+", text) if b.strip()]
        if len(blocks) > 1:
            segs = [{"title": "", "body": [b]} for b in blocks]
        else:            # 整段长文 → 按段落凑 ~1200 字一场
            segs, buf = [], ""
            for p in re.split(r"\n\s*\n", text):
                p = p.strip()
                if not p:
                    continue
                if buf and len(buf) + len(p) > 1200:
                    segs.append({"title": "", "body": [buf]}); buf = ""
                buf = (buf + "\n\n" + p) if buf else p
            if buf:
                segs.append({"title": "", "body": [buf]})
    out = []
    for s in segs:
        body = ("\n".join(s["body"]) if isinstance(s["body"], list) else s["body"]).strip()
        if body or s["title"]:
            out.append({"title": s["title"], "body": body})
    return out


def merge_projects(source_dirs, target_dir, title):
    """把多个 VN 项目按顺序拼成一个大剧本：各项目场景加『卷N-』前缀避免冲突，重写其内部 goto，
    并把前一项目的各结局接到下一项目的开头(@end→goto)，串成一条可连贯走完数小时的长剧本。返回总场数。"""
    blocks = []
    for i, src in enumerate(source_dirs, 1):
        sd = os.path.join(src, "剧本")
        if not os.path.isdir(sd):
            continue
        parsed = []
        for route in sorted(os.listdir(sd)):
            rdir = os.path.join(sd, route)
            if not os.path.isdir(rdir) or route.startswith(".") or route.startswith("_"):
                continue
            for p in sorted(glob.glob(os.path.join(rdir, "*.md"))):
                parsed.append((parse_scene(route, p), route, p))
        if not parsed:
            continue
        pref = f"卷{i}"
        idmap = {}
        for s, route, p in parsed:
            tok = s["id"].split("/", 1)[1]
            idmap[s["id"]] = f"{pref}-{route}/{tok}"
        ids = {s["id"]: s for s, _, _ in parsed}
        start = start_id([s for s, _, _ in parsed], ids)
        endings = [s["id"] for s, _, _ in parsed if s["is_end"] or s["explicit_end"]]
        blocks.append({"pref": pref, "parsed": parsed, "idmap": idmap,
                       "start": idmap.get(start), "endings": [idmap[e] for e in endings]})
    if not blocks:
        return 0
    os.makedirs(os.path.join(target_dir, "剧本"), exist_ok=True)
    total = 0
    for bi, b in enumerate(blocks):
        nextstart = blocks[bi + 1]["start"] if bi < len(blocks) - 1 else None
        for s, route, p in b["parsed"]:
            tok = s["id"].split("/", 1)[1]
            newroute = f"{b['pref']}-{route}"
            raw = open(p, encoding="utf-8").read()
            for old, new in sorted(b["idmap"].items(), key=lambda kv: -len(kv[0])):  # 长ID优先，避免子串误替
                raw = re.sub(r"(?<![\w/·-])" + re.escape(old) + r"(?![\w/·-])", new, raw)
            raw = re.sub(r"(?m)^场景:\s*.*$", f"场景: {newroute}/{tok}", raw, 1)
            raw = re.sub(r"(?m)^路线:\s*.*$", f"路线: {newroute}", raw, 1)
            if (s["is_end"] or s["explicit_end"]) and nextstart:
                if re.search(r"(?m)^\s*@end\s*$", raw):
                    raw = re.sub(r"(?m)^\s*@end\s*$", f"-> goto {nextstart}", raw)
                else:
                    raw = raw.rstrip() + f"\n\n-> goto {nextstart}\n"
            safe = re.sub(r'[\\/:*?"<>|]', "", s["title"])[:20] or tok
            outp = os.path.join(target_dir, "剧本", newroute, f"{tok}-{safe}.md")
            os.makedirs(os.path.dirname(outp), exist_ok=True)
            open(outp, "w", encoding="utf-8").write(raw)
            total += 1
    nv = os.path.join(target_dir, ".nv"); os.makedirs(nv, exist_ok=True)
    json.dump({"_meta": {"title": title, "gametype": "galgame恋爱", "length": "长篇",
                         "merged": [os.path.basename(s.rstrip("/\\")) for s in source_dirs]},
               "concept": "（多项目拼接）", "protagonist": {}},
              open(os.path.join(nv, "vn_bible.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    open(os.path.join(nv, "genre.txt"), "w", encoding="utf-8").write("galgame视觉小说\n")
    return total


def repcheck_report(scenes):
    """无LLM·全剧本去重检测：高频4字片段 + 身体动作口头禅 + 重复 @bg 地点。"""
    from collections import Counter
    allt = "\n".join("\n".join(l.get("text", "") for l in s["lines"] if l["t"] in ("say", "narr")) for s in scenes)
    c = Counter()
    for line in allt.split("\n"):
        x = re.sub(r"[^一-鿿]", "", line)
        for i in range(len(x) - 3):
            c[x[i:i+4]] += 1
    phrases = [[k, v] for k, v in c.most_common(40) if v >= 6][:18]
    TICS = ["后颈", "嘴角", "心脏", "指尖", "余光", "喉咙", "耳根", "睫毛", "勾起", "顿了顿", "愣了一下",
            "愣了愣", "低下头", "抿了抿", "深吸一口", "挑了挑眉", "不自觉地", "几不可闻", "几不可察", "鬼使神差", "撞了一下"]
    actions = [[w, allt.count(w)] for w in TICS if allt.count(w) >= 6]
    bg = Counter()
    for s in scenes:
        for l in s["lines"]:
            if l["t"] == "dir" and l.get("key", "").lower() == "bg":
                bg[(l.get("arg", "").split("/")[0]).strip()] += 1
    bgdup = [[k, v] for k, v in bg.most_common(10) if v >= 4 and k]
    return {"phrases": phrases, "actions": actions, "bgdup": bgdup}


_DESLOP_MK = re.compile(r"^\s*(@|\*\s|[-•]\s|\?\s|->|=>|goto|跳转|好感\.|线索\.|理智\.|信任\.|证据\.|进度\.|属性\.|flag\.|set\s|@end)")


def run_deslop(scenes, writerprov, maxn=8):
    """对重复最严重的若干场，LLM 改写正文去同质化；守护标记行不被破坏。返回 {changed, avoid, touched}。"""
    rep = repcheck_report(scenes)
    avoid = [p for p, _ in rep["phrases"] if len(p) >= 3] + [a for a, _ in rep["actions"]]
    avoid = list(dict.fromkeys(avoid))
    if not avoid:
        return {"changed": 0, "avoid": [], "touched": []}

    def score(s):
        b = " ".join(l.get("text", "") for l in s["lines"] if l["t"] in ("say", "narr"))
        return sum(b.count(a) for a in avoid)
    ranked = [s for s in sorted(scenes, key=score, reverse=True) if score(s) > 0][:maxn]
    if not ranked:
        return {"changed": 0, "avoid": avoid[:18], "touched": []}
    cfg = nvlib.load_keys()
    # 润色固定走 polisher（deepseek，中文润色好且便宜）
    wc, wm = nvlib.client_for(cfg, writerprov or nvlib.conf("models", "polisher", "deepseek"))
    avoidstr = "、".join(avoid[:24])
    sysp = ("你是中文润色师。改写下面视觉小说场景正文，**消除过度重复的表达**——尤其这些被全剧用滥的词/短语，换说法或删："
            + avoidstr + "。**所有标记行必须原样保留、一字不动**(@bg/@bgm/@se、`* 选择`、`- 选项`、`? 条件`、"
            "`-> goto`、`@end`、`好感.X +N` 等)。保持剧情、人名、对白含义不变，只换措辞、降低同质感、自然不出戏。"
            "直接输出改后正文，全简体中文。")

    def mk(t):
        return [l for l in t.split("\n") if _DESLOP_MK.match(l)]
    touched = []
    for s in ranked:
        raw = open(s["path"], encoding="utf-8").read()
        m = re.match(r"(\s*---.*?---\s*\n?)(.*)$", raw, re.S)
        fm, body = (m.group(1), m.group(2)) if m else ("", raw)
        new = nvlib.chat(wc, wm, sysp, body[:5000], temperature=0.55)
        if not new or new.startswith("__ERROR__"):
            continue
        new = _dekana_directives(new).strip()
        if len(mk(new)) < len(mk(body)):   # 守护：标记行变少 → 放弃(防破坏接线)
            continue
        _backup_write(s["path"], fm + new + "\n")
        touched.append(s["id"])
    return {"changed": len(touched), "avoid": avoid[:18], "touched": touched}


IMPORT_SYS = ("把给定的小说/剧本片段转成视觉小说对白方言：开头给一行 `@bg 地点/时段/天气`(从文中推断，没有就合理拟)；"
              "人物对白写成 `角色（表情）：台词`(表情可省)；旁白/动作直接成行(保持原视角)。"
              "**严格保留原文的剧情、人名、含义——不要改写情节、不要增删内容、不要评论**，只做格式转换。"
              "**不要**输出 frontmatter/选择项/goto/@end/数值(由系统拼接)。全部简体中文。")


def _collect_vars(scenes):
    """收集全剧本数值变量与 flag，给 ink/yarn 一个安全标识符映射。"""
    nums, flags = set(), set()
    for s in scenes:
        blob = json.dumps(s, ensure_ascii=False)
        for m in re.finditer(r"(好感|线索|理智|信任|证据|进度|属性)\.([^\s\"'+\-><=]+)", blob):
            nums.add(f"{m.group(1)}.{m.group(2)}")
        for m in re.finditer(r"flag\.([^\s\"'=><\\]+)", blob):
            flags.add("flag." + m.group(1))
    vmap = {}
    for i, v in enumerate(sorted(nums), 1):
        vmap[v] = f"v{i}"
    for i, v in enumerate(sorted(flags), 1):
        vmap[v] = f"f{i}"
    return nums, flags, vmap


def _safe_id(sid):
    return "k_" + re.sub(r"\W", "_", sid)


def export_unity(scenes, ids, routes, outdir, title):
    """导出 Unity 可直接吃的结构化脚本：JSON(通用) + Ink + Yarn。落 <书名>剧本/unity/。"""
    ud = os.path.join(outdir, "unity"); os.makedirs(ud, exist_ok=True)
    start = start_id(scenes, ids)
    nums, flags, vmap = _collect_vars(scenes)
    safe = re.sub(r'[\\/:*?"<>|]', "_", title)

    # ---- JSON（最通用，自带解析好的 lines/edges/vars）----
    data = {"title": title, "start": start, "routes": routes,
            "variables": {"numbers": sorted(nums), "flags": sorted(flags)}, "scenes": []}
    for s in scenes:
        data["scenes"].append({"id": s["id"], "route": s["route"], "title": s["title"],
                               "isEnd": s["is_end"] or s["explicit_end"], "fx": s["fx"],
                               "lines": s["lines"], "edges": s["edges"]})
    open(os.path.join(ud, safe + ".json"), "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False, indent=2))

    def conv_eff(e):
        m = re.search(r"(好感|线索|理智|信任|证据|进度|属性)\.([^\s+\-]+)\s*([+\-]\s*\d+)", e)
        if m:
            return vmap.get(f"{m.group(1)}.{m.group(2)}"), int(m.group(3).replace(" ", ""))
        f = re.search(r"flag\.([^\s=]+)", e)
        if f:
            return vmap.get("flag." + f.group(1)), "flag"
        return None, None

    def conv_cond(c):
        m = re.search(r"(好感|线索|理智|信任|证据|进度|属性)\.([^\s><=]+)\s*(>=|<=|==|>|<)\s*(\d+)", c)
        if m:
            return vmap.get(f"{m.group(1)}.{m.group(2)}"), m.group(3), m.group(4)
        f = re.search(r"flag\.([^\s><=]+)", c)
        if f:
            return vmap.get("flag." + f.group(1)), "flag", None
        return None, None, None

    # ---- Ink ----
    L = [f"// {title} — 由 nv vn 导出（场景名见注释）", ""]
    for v in sorted(nums):
        L.append(f"VAR {vmap[v]} = 0  // {v}")
    for v in sorted(flags):
        L.append(f"VAR {vmap[v]} = false  // {v}")
    L += ["", f"-> {_safe_id(start)}", ""]
    for s in scenes:
        L.append(f"=== {_safe_id(s['id'])} ===  // {s['id']} {s['title']}")
        for e in s["fx"]:
            vn_, val = conv_eff(e)
            if vn_ and val == "flag":
                L.append(f"~ {vn_} = true")
            elif vn_:
                L.append(f"~ {vn_} += {val}")
        for ln in s["lines"]:
            if ln["t"] == "say":
                L.append(f"{ln['who']}: {ln['text']}")
            elif ln["t"] == "narr":
                L.append(ln["text"])
            elif ln["t"] == "dir":
                L.append(f"# {ln['key']}: {ln['arg']}")
        chs = [l for l in s["lines"] if l["t"] == "choice"]
        if chs:
            for o in chs[0]["ref"]["options"]:
                L.append(f"+ [{o['text']}]")
                for e in o.get("effects", []):
                    vn_, val = conv_eff(e)
                    if vn_ and val == "flag":
                        L.append(f"    ~ {vn_} = true")
                    elif vn_:
                        L.append(f"    ~ {vn_} += {val}")
                L.append(f"    -> {_safe_id(o['goto'])}" if o.get("goto") else "    -> END")
        else:
            conds = [l for l in s["lines"] if l["t"] == "cond"]
            for l in conds:
                vn_, op, val = conv_cond(l["cond"])
                if vn_ and op == "flag":
                    L.append(f"{{ {vn_}: -> {_safe_id(l['goto'])} }}")
                elif vn_:
                    L.append(f"{{ {vn_} {op} {val}: -> {_safe_id(l['goto'])} }}")
            seq = next((l for l in s["lines"] if l["t"] == "goto"), None)
            if s["is_end"] or s["explicit_end"]:
                L.append("-> END")
            elif seq:
                L.append(f"-> {_safe_id(seq['goto'])}")
            elif s["edges"]:
                L.append(f"-> {_safe_id(s['edges'][-1]['to'])}")
            else:
                L.append("-> END")
        L.append("")
    open(os.path.join(ud, safe + ".ink"), "w", encoding="utf-8").write("\n".join(L))

    # ---- Yarn Spinner ----
    Y = []
    for s in scenes:
        Y.append(f"title: {_safe_id(s['id'])}")
        Y.append(f"// {s['id']} {s['title']}")
        Y.append("---")
        for e in s["fx"]:
            vn_, val = conv_eff(e)
            if vn_ and val == "flag":
                Y.append(f"<<set ${vn_} to true>>")
            elif vn_:
                Y.append(f"<<set ${vn_} to ${vn_} + {val}>>")
        for ln in s["lines"]:
            if ln["t"] == "say":
                Y.append(f"{ln['who']}: {ln['text']}")
            elif ln["t"] == "narr":
                Y.append(ln["text"])
            elif ln["t"] == "dir":
                Y.append(f"// {ln['key']}: {ln['arg']}")
        chs = [l for l in s["lines"] if l["t"] == "choice"]
        if chs:
            for o in chs[0]["ref"]["options"]:
                Y.append(f"-> {o['text']}")
                for e in o.get("effects", []):
                    vn_, val = conv_eff(e)
                    if vn_ and val == "flag":
                        Y.append(f"    <<set ${vn_} to true>>")
                    elif vn_:
                        Y.append(f"    <<set ${vn_} to ${vn_} + {val}>>")
                if o.get("goto"):
                    Y.append(f"    <<jump {_safe_id(o['goto'])}>>")
        else:
            for l in [x for x in s["lines"] if x["t"] == "cond"]:
                vn_, op, val = conv_cond(l["cond"])
                if vn_ and op == "flag":
                    Y.append(f"<<if ${vn_}>>\n<<jump {_safe_id(l['goto'])}>>\n<<endif>>")
                elif vn_:
                    Y.append(f"<<if ${vn_} {op} {val}>>\n<<jump {_safe_id(l['goto'])}>>\n<<endif>>")
            seq = next((l for l in s["lines"] if l["t"] == "goto"), None)
            if not (s["is_end"] or s["explicit_end"]):
                if seq:
                    Y.append(f"<<jump {_safe_id(seq['goto'])}>>")
                elif s["edges"]:
                    Y.append(f"<<jump {_safe_id(s['edges'][-1]['to'])}>>")
        Y.append("==="); Y.append("")
    open(os.path.join(ud, safe + ".yarn"), "w", encoding="utf-8").write("\n".join(Y))
    open(os.path.join(ud, "变量对照.txt"), "w", encoding="utf-8-sig").write(
        "Ink/Yarn 变量名 ↔ 剧本变量\n\n" + "\n".join(f"{kk} = {vv}" for vv, kk in
        sorted({v: k for k, v in vmap.items()}.items())))
    print(f"   ✓ Unity → {ud}（{safe}.json / .ink / .yarn + 变量对照.txt）")


def export_txt(scenes, routes, outdir, title):
    os.makedirs(outdir, exist_ok=True)
    by_route = defaultdict(list)
    for s in scenes:
        by_route[s["route"]].append(s)
    combined = [f"《{title}》剧本（分支·可读txt）\n"]
    for route in routes:
        buf = [f"# 路线：{route}\n"]
        for s in sorted(by_route[route], key=lambda x: x["tok"]):
            buf.append(f"\n=== {s['id']} 〔{s['title']}〕 ===")
            for ln in s["lines"]:
                txt = line_to_text(ln)
                if txt:
                    buf.append(txt)
        block = "\n".join(buf)
        safe = re.sub(r'[\\/:*?"<>|]', "_", route)
        open(os.path.join(outdir, f"{safe}.txt"), "w", encoding="utf-8-sig").write(block + "\n")
        combined.append(block)
    open(os.path.join(outdir, f"{title}-全剧本.txt"), "w", encoding="utf-8-sig").write("\n\n".join(combined) + "\n")
    print(f"   ✓ txt → {outdir}（逐路线 + 全剧本合订）")


def export_web(scenes, ids, routes, outdir, title):
    os.makedirs(outdir, exist_ok=True)
    start = start_id(scenes, ids)
    data = {"title": title, "start": start, "scenes": {}}
    for s in scenes:
        data["scenes"][s["id"]] = {
            "id": s["id"], "route": s["route"], "title": s["title"],
            "lines": s["lines"], "edges": s["edges"], "fx": s["fx"],
            "isEnd": s["is_end"] or s["explicit_end"],
        }
    payload = json.dumps(data, ensure_ascii=False)
    htmlpage = WEB_TEMPLATE.replace("/*__DATA__*/", payload).replace("__TITLE__", html.escape(title))
    out = os.path.join(outdir, "index.html")
    open(out, "w", encoding="utf-8").write(htmlpage)
    print(f"   ✓ web → {out}（浏览器双击打开：点选项走分支、看好感/flag、随时跳场景）")


def cmd_export(args):
    scenes, ids, routes = scan()
    if not scenes:
        print("剧本/ 下还没有场景。"); return
    title = args.title or book_title()
    outdir = args.dir or os.path.join(ROOT, f"{title}剧本")
    fmt = args.format
    if fmt in ("txt", "both", "storylines"):
        if fmt != "storylines":
            export_txt(scenes, routes, outdir, title)
        export_storylines(scenes, ids, outdir, title)   # 一键导出所有完整故事线
    if fmt in ("web", "both"):
        export_web(scenes, ids, routes, outdir, title)
    if fmt in ("unity", "both"):
        export_unity(scenes, ids, routes, outdir, title)   # Unity 结构化：json/ink/yarn
    print(f"\n✅ 导出完成 → {outdir}（派生只读，可随时重建，不污染 剧本/ 源）")


def book_title():
    # 从 进度.md / 设定 里找《…》；否则用目录名
    for rel in ("进度.md", "设定/世界观.md"):
        p = os.path.join(ROOT, rel)
        if os.path.exists(p):
            m = re.search(r"《([^》]+)》", open(p, encoding="utf-8").read())
            if m:
                return m.group(1)
    return os.path.basename(ROOT.rstrip("/\\")).replace("新书-", "")


# ---------------- new 脚手架（无LLM） ----------------
def cmd_new(args):
    base = args.dir or ROOT
    heroines = [h.strip() for h in (args.heroines or "莱,慧").split(",") if h.strip()]
    sdir = os.path.join(base, "剧本")
    if os.path.isdir(sdir) and glob.glob(os.path.join(sdir, "*", "*.md")) and not args.force:
        print(f"⚠ {sdir} 已有场景。加 --force 覆盖示例，或直接编辑现有场景。"); return

    def w(rel, content):
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.exists(p) and not args.force:
            print(f"   ⚠ 跳过已存在 {rel}"); return
        open(p, "w", encoding="utf-8").write(content.strip() + "\n")
        print(f"   ✓ {rel}")

    # 共通线
    h0, h1 = (heroines + ["莱", "慧"])[:2]
    w(f"剧本/{COMMON_ROUTE}/01-序章.md", SCENE_TPL_01.format(h0=h0, h1=h1))
    w(f"剧本/{COMMON_ROUTE}/02-分歧.md", SCENE_TPL_02.format(h0=h0, h1=h1))
    # 各女主线
    for h in heroines:
        w(f"剧本/{h}线/01-独处.md", SCENE_TPL_ROUTE.format(h=h))
    # 结局
    for h in heroines:
        w(f"剧本/{ENDING_ROUTE}/true{h}-圆满.md",
          SCENE_TPL_END.format(kindid=f"true{h}", kind=f"True End·{h}", note=f"与{h}好感达标的圆满结局"))
    w(f"剧本/{ENDING_ROUTE}/bad-错过.md",
      SCENE_TPL_END.format(kindid="bad", kind="Bad End", note="未达任何女主好感阈值，独自一人"))
    # 账本 & 文档
    w("追踪/标志与好感.md", FLAG_LEDGER.format(rows="\n".join(
        f"| 好感.{h} | 对{h}的好感度 | 选项加减 | 结局门判定 |" for h in heroines)))
    w("追踪/结局表.md", ENDING_TABLE.format(rows="\n".join(
        f"| 结局/true{h} | True End·{h} | 好感.{h} >= 80 | {h}线 |" for h in heroines) +
        "\n| 结局/bad | Bad End | 无女主达标 | 共通线 |"))
    w("大纲/路线图.md", ROUTEMAP_DOC.format(common=COMMON_ROUTE,
        routes="、".join(f"{h}线" for h in heroines)))
    # genre + 节拍覆盖
    nvdir = os.path.join(base, ".nv")
    os.makedirs(nvdir, exist_ok=True)
    gp = os.path.join(nvdir, "genre.txt")
    if not os.path.exists(gp) or args.force:
        open(gp, "w", encoding="utf-8").write("galgame视觉小说\n")
        print("   ✓ .nv/genre.txt = galgame视觉小说")
    cp = os.path.join(nvdir, "config.toml")
    if not os.path.exists(cp):
        open(cp, "w", encoding="utf-8").write(VN_PACE_CFG)
        print("   ✓ .nv/config.toml（VN 密节拍 + vn.start）")
    print(f"\n✅ galgame 剧本工程已脚手架 → {base}")
    print(f"   路线：{COMMON_ROUTE} + {'、'.join(h+'线' for h in heroines)} + {ENDING_ROUTE}")
    print("   下一步：")
    print(f"   ① nv use {base}")
    print("   ② 编辑 剧本/ 下场景（方言见 序章 示例）；女主设定可 nv new 或手填 设定/人物.md")
    print("   ③ nv vn graph（看图）→ nv vn validate（查DAG）→ nv vn export --format both（出网页+txt）")


# ---------------- 模板字符串 ----------------
SCENE_TPL_01 = """---
场景: 共通线/01
标题: 序章
路线: 共通线
---
@bg 学院正门/朝
@bgm 日常

　　新学期的早晨，樱花落在肩头。

{h0}（微笑）：早啊，转学生。
主角：……早。
{h1}（小声）：那家伙又在等你了。

-> goto 共通线/02
"""

SCENE_TPL_02 = """---
场景: 共通线/02
标题: 分歧
路线: 共通线
---
@bg 学院天台/夕
@bgm 黄昏

　　放学的钟声响起，两条岔路摆在面前。

* 选择：放学后去哪
  - 去旧书店找{h0} -> 好感.{h0} +10 -> goto {h0}线/01
  - 去天文社找{h1} -> 好感.{h1} +10 -> goto {h1}线/01
"""

SCENE_TPL_ROUTE = """---
场景: {h}线/01
标题: 独处
路线: {h}线
---
@bg 放学后/室内
@bgm {h}的主题

{h}（脸红）：……只有我们两个了呢。
主角：嗯。

? 好感.{h} >= 80 -> goto 结局/true{h}
-> goto 结局/bad
"""

SCENE_TPL_END = """---
场景: 结局/{kindid}
标题: {kind}
路线: 结局
---
@bg 结局/CG
@bgm 片尾

　　{note}。

@end
"""

FLAG_LEDGER = """# 标志与好感账本（VN·分支状态）

> flag 与好感度变量：在哪设、在哪判、gate 哪条线/结局。源由 剧本/ 场景扫描派生，
> 本表为人读文档；一致性由 `nv vn validate`（set↔check）校验。

| 变量 | 含义 | 何处设置 | 何处判定 |
|------|------|---------|---------|
{rows}
"""

ENDING_TABLE = """# 结局表（VN·多结局）

> 每个结局的进入条件与所属路线。`nv vn validate` 校验每个结局是否可达。

| 结局ID | 名称 | 进入条件 | 所属路线 |
|--------|------|---------|---------|
{rows}
"""

ROUTEMAP_DOC = """# 路线图（人读文档·真相源在 剧本/ 场景）

> DAG 由场景文件的 goto/选项自动派生，本文档仅供规划。看实时图：`nv vn graph`。

## 结构
- **{common}**：所有玩家共享的开场，到【分歧点】分流。
- **个别线**：{routes}——各女主专属剧情，沿线累加好感。
- **结局/**：True/Good/Bad 多结局，由好感阈值 + flag 组合 gate。

## 方言速查（场景正文）
```
@bg 地点/时段      演出标记（bg/bgm/se/cg/立绘…）
旁白直接成行
角色（表情）：台词
* 选择：提示
  - 选项文本 -> 好感.X +10 -> goto 路线/编号
? 好感.X >= 80 -> goto 结局/trueX     条件跳转
-> goto 共通线/02                     无条件跳转
@end                                  结局终止
```
"""

VN_PACE_CFG = """# 本书项目级配置（覆盖全局 工具/config.toml）。VN 用密节拍。
[pace]
big_hook_min = "4"
big_hook_max = "8"

[vn]
# 起点场景ID（缺省取 共通线 最小编号）
start = "共通线/01"
"""

# 自包含网页阅读器：内嵌全部场景，点选项走分支、显示好感/flag、可跳任意场景。
WEB_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 剧本预览</title>
<link rel="icon" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMiAzMiI+PHJlY3Qgd2lkdGg9IjMyIiBoZWlnaHQ9IjMyIiByeD0iNyIgZmlsbD0iIzdiNWVhNyIvPjxnIHN0cm9rZT0iI2ZmZiIgc3Ryb2tlLXdpZHRoPSIyLjQiIHN0cm9rZS1saW5lY2FwPSJyb3VuZCI+PHBhdGggZD0iTTEwIDE2TDIwLjUgOSIvPjxwYXRoIGQ9Ik0xMCAxNkwyMC41IDIzIi8+PC9nPjxnIGZpbGw9IiNmZmYiPjxjaXJjbGUgY3g9IjgiIGN5PSIxNiIgcj0iMy4yIi8+PGNpcmNsZSBjeD0iMjIiIGN5PSI4IiByPSIzLjIiLz48Y2lyY2xlIGN4PSIyMiIgY3k9IjI0IiByPSIzLjIiLz48L2c+PC9zdmc+">
<style>
:root{color-scheme:light dark}
body{margin:0;font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif;background:#f6f4ef;color:#222}
@media(prefers-color-scheme:dark){body{background:#1c1c20;color:#e6e6e6}}
header{position:sticky;top:0;background:#7b5ea7;color:#fff;padding:10px 16px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
header b{font-size:18px}
main{display:flex;gap:0;min-height:calc(100vh - 52px)}
#side{width:230px;border-right:1px solid #0002;overflow:auto;padding:8px;font-size:13px;flex:none}
#side h4{margin:10px 4px 4px;color:#7b5ea7}
#side a{display:block;padding:3px 6px;border-radius:5px;color:inherit;text-decoration:none;cursor:pointer}
#side a:hover{background:#7b5ea733}
#side a.end{color:#c0392b}
#stage{flex:1;padding:22px 26px;max-width:760px}
.scene-h{color:#7b5ea7;font-weight:700;margin-bottom:10px}
.dir{color:#888;font-style:italic;font-size:13px;margin:6px 0}
.narr{margin:8px 0;color:inherit;opacity:.92}
.say{margin:8px 0;padding:8px 12px;background:#fff8;border-radius:8px}
.say .who{font-weight:700;color:#7b5ea7}
.choice{margin:14px 0;padding:10px;border:1px dashed #7b5ea7;border-radius:10px}
.choice .p{font-weight:700;margin-bottom:6px}
button.opt{display:block;width:100%;text-align:left;margin:5px 0;padding:9px 12px;border:1px solid #7b5ea7;
 background:#7b5ea7;color:#fff;border-radius:8px;cursor:pointer;font:inherit}
button.opt:hover{background:#63488c}
.cond{margin:10px 0;color:#2980b9;font-size:14px}
.next{margin:16px 0}
.next button{padding:9px 16px;border:0;background:#7b5ea7;color:#fff;border-radius:8px;cursor:pointer;font:inherit}
.end{margin:20px 0;padding:14px;background:#c0392b22;border-radius:10px;text-align:center;font-weight:700;color:#c0392b}
#state{font-size:13px}#state b{color:#ffe}
.pill{display:inline-block;background:#fff3;border-radius:10px;padding:2px 8px;margin:0 3px}
.bc{font-size:12px;color:#888;margin-bottom:8px}
</style></head><body>
<header><b>__TITLE__</b><span>分支剧本预览</span>
<span id="state"></span>
<span style="margin-left:auto"><button onclick="restart()" style="padding:6px 12px;border:0;border-radius:6px;cursor:pointer">↻ 从头</button></span>
</header>
<main>
<div id="side"></div>
<div id="stage"></div>
</main>
<script>
const DATA = /*__DATA__*/;
let cur=null, aff={}, flags={}, hist=[];
function setState(){let s='好感：';const a=Object.keys(aff);
 s+= a.length? a.map(k=>`<span class="pill">${k} ${aff[k]}</span>`).join(''):'—';
 const f=Object.keys(flags).filter(k=>flags[k]);
 if(f.length) s+=' flag：'+f.map(k=>`<span class="pill">${k}</span>`).join('');
 document.getElementById('state').innerHTML=s;}
function applyEffects(effs){(effs||[]).forEach(e=>{
 let m=e.match(/(好感|线索|理智|信任|证据|进度|属性)\.([^\s+\-]+)\s*([+\-]\s*\d+)/);
 if(m){const k=m[1]+'.'+m[2];aff[k]=(aff[k]||0)+parseInt(m[3].replace(/\s/g,''));return;}
 let f=e.match(/flag\.([^\s=]+)\s*=\s*(\S+)/)||e.match(/set\s+([^\s=]+)/);
 if(f){flags[f[1]]=true;}
});}
function evalCond(c){
 let m=c.match(/(好感|线索|理智|信任|证据|进度|属性)\.([^\s><=]+)\s*(>=|<=|==|>|<)\s*(\d+)/);
 if(m){let v=aff[m[1]+'.'+m[2]]||0,n=+m[4],op=m[3];return op=='>='?v>=n:op=='<='?v<=n:op=='>'?v>n:op=='<'?v<n:v==n;}
 let f=c.match(/flag\.([^\s><=]+)/);
 if(f)return !!flags[f[1]];
 return true;}
function go(id){if(!DATA.scenes[id]){render(null,id);return;}cur=id;hist.push(id);applyEffects(DATA.scenes[id].fx);render(DATA.scenes[id]);}
function render(sc,missing){const st=document.getElementById('stage');setState();
 if(!sc){st.innerHTML=`<div class="end">⚠ 跳转目标不存在：${missing||''}<br>（请到 nv vn validate 修悬空 goto）</div>`;return;}
 let h=`<div class="bc">${hist.slice(-6).join(' → ')}</div><div class="scene-h">${sc.route} · ${sc.title}　<small>${sc.id}</small></div>`;
 let auto=null;
 sc.lines.forEach(ln=>{
  if(ln.t=='dir')h+=`<div class="dir">〔${ln.key}：${ln.arg}〕</div>`;
  else if(ln.t=='fx')h+=`<div class="dir">〔${esc(ln.eff)}〕</div>`;
  else if(ln.t=='narr')h+=`<div class="narr">${esc(ln.text)}</div>`;
  else if(ln.t=='say')h+=`<div class="say"><span class="who">${esc(ln.who)}</span>${ln.emo?'（'+esc(ln.emo)+'）':''}：「${esc(ln.text)}」</div>`;
  else if(ln.t=='choice'){h+=`<div class="choice"><div class="p">${esc(ln.ref.prompt)}</div>`;
    ln.ref.options.forEach((o,i)=>{h+=`<button class="opt" onclick='choose("${sc.id}",${i})'>${esc(o.text)}${o.goto?'':' ⚠无目标'}</button>`;});
    h+=`</div>`;}
  else if(ln.t=='cond'){h+=`<div class="cond">若 ${esc(ln.cond)} → ${ln.goto}</div>`;if(auto===null&&evalCond(ln.cond))auto=ln.goto;}
  else if(ln.t=='goto'){if(auto===null)auto=ln.goto;}
 });
 const hasChoice=sc.lines.some(l=>l.t=='choice');
 if(sc.isEnd){h+=`<div class="end">— ${sc.title} · 终 —</div>`;}
 else if(!hasChoice&&auto){h+=`<div class="next"><button onclick='go(${JSON.stringify(auto)})'>下一场 → ${auto}</button></div>`;}
 else if(!hasChoice&&!auto){h+=`<div class="end">⚠ 无出口（死锁）—— nv vn validate 会报</div>`;}
 st.innerHTML=h;window.scrollTo(0,0);}
function choose(sid,i){const o=DATA.scenes[sid].lines.find(l=>l.t=='choice').ref.options[i];
 applyEffects(o.effects);if(o.goto)go(o.goto);else render(DATA.scenes[sid]);}
function restart(){aff={};flags={};hist=[];go(DATA.start);}
function esc(s){return (s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
function buildSide(){const by={};Object.values(DATA.scenes).forEach(s=>{(by[s.route]=by[s.route]||[]).push(s);});
 let h='';Object.keys(by).forEach(r=>{h+=`<h4>${r}</h4>`;by[r].sort((a,b)=>a.id<b.id?-1:1).forEach(s=>{
  h+=`<a class="${s.isEnd?'end':''}" onclick='go(${JSON.stringify(s.id)})'>${s.title} <small>${s.id.split('/')[1]||''}</small></a>`;});});
 document.getElementById('side').innerHTML=h;}
buildSide();restart();
</script></body></html>"""


# ================= LLM 自动生成 =================
# 模型分工：planner（结构/企划 JSON，强推理，默认 openai）+ writer（中文对白，默认 deepseek）。
GEN_SYS_PLAN = ("你是顶尖互动剧本(galgame/视觉小说/文字游戏)企划+编剧。基于题材预设、套路与结构，产出庞大、"
                "自洽、可直接开写的分支剧本企划。**只输出 JSON**，不要解释、不要代码块包裹。具体到人名/"
                "场景/情节梗概/秘密/结局，绝不空话套话；严格贴合给定语域与人物差异化。")

# 游戏类型注册表（形式·与世界背景/--setting 正交）。引擎/校验/工作室/导出/试玩 全类型通用，
# 只有"生成结构"按类型分派（build_specs 的 _build_*）。
GAMETYPES = {
    "galgame恋爱": "恋爱养成：共通线→分歧→各女主线(起承転結)→True/Good/Bad（变量：好感）",
    "侦探推理": "破案推理：案发→调查取证(线索累计)→推理→指认(无法反悔)→真相/误判/悬案（变量：线索）",
    "恐怖生存": "恐怖生存：进入→探索(理智增减·搜关键道具)→遭遇高潮→生还/真相/惨死（变量：理智+道具）",
    "多线抉择": "群像道德抉择：序章→数次重大抉择(信任增减)→终局→光明/灰色/黑暗（变量：信任）",
    "养成模拟": "养成育成：序章→数回合培养(分配属性)→考核→按最高属性分多结局（变量：属性·多维）",
    "文字解谜": "解谜冒险：进入→数个谜题房(找道具+推进度)→最终谜题→通关/真相/困住（变量：进度+道具）",
    "科学ADV": "科学冒险/时间循环：日常异变→发现可改变过去的机制→为救人反复尝试(世界线变动)→残酷真相→打破循环True/各拯救结局/陷入循环Bad（变量：羁绊/世界线·参考命运石之门）",
    "乙女恋爱": "乙女向恋爱：女主角攻略多位男主→共通线分歧→各男主线(起承転結)→True/Good/Bad（变量：好感·性别镜像 galgame）",
    "纯爱催泪": "纯爱催泪(泣ゲー)：相遇→相知相守的温暖日常→命运/疾病/离别的重击→含泪的释然或圆满（变量：羁绊·重在催泪与治愈）",
    "穿越爽文": "穿越/重生爽文：穿越觉醒金手指→扮猪吃虎打脸逆袭(实力/威望节节攀升)→分支(不同红颜/势力/路线)→各线高潮封神·多结局（变量：威望·爽点密集、打脸连连）",
    "线性主线": "线性主线恋爱：一条主线贯穿全程，沿途多个选择点(影响各女主好感·可引小分支再合并回主线)，结局按好感/真相分——多女主好感并行、像真正的游戏（变量：可多个好感）",
}
GAMETYPE_GENRE = {"galgame恋爱": "galgame视觉小说", "侦探推理": "侦探推理", "恐怖生存": "恐怖生存",
                  "多线抉择": "多线抉择", "养成模拟": "养成模拟", "文字解谜": "文字解谜",
                  "科学ADV": "科学ADV", "乙女恋爱": "galgame视觉小说", "纯爱催泪": "galgame视觉小说",
                  "穿越爽文": "穿越爽文", "线性主线": "galgame视觉小说"}

DETECTIVE_SCHEMA = (
    '{"concept":"核心卖点一句","theme":"主题一句","stage":"舞台/时代/地点一句",'
    '"protagonist":{"name":"侦探名","desc":"处境一句","voice":"声口/推理口吻"},'
    '"victim":"被害者与案情一句",'
    '"suspects":[{"name":"嫌疑人名","appearance":"外貌一句","voice":"说话特征",'
    '"motive":"作案动机","alibi":"不在场证明/说辞","is_culprit":false,'
    '"clue":"指向TA的关键线索(真凶的要能闭环)","red_herring":"看着可疑实则无辜的隐情(红鲱鱼·只对无辜者)"}],'
    '"truth":"真相一句(谁·如何·为何)",'
    '"intro":[{"title":"场景标题","summary":"案发/勘查梗概一句","on_stage":["在场角色"]}],'
    '"investigation":[{"title":"场景标题","summary":"取证/问询梗概一句(多来源:物证/口供/现场/记录)","on_stage":["在场角色"]}]}'
    '　铁律：suspects 中**有且仅有一人** is_culprit=true；真凶线索要能闭环，红鲱鱼只挂无辜者。')

CHOICES_SCHEMA = (
    '{"concept":"核心卖点一句","theme":"贯穿主题一句","stage":"舞台/时代/处境一句",'
    '"protagonist":{"name":"主角名","desc":"主角处境与权力一句","voice":"声口/内心独白特征"},'
    '"dilemma":"贯穿全程的核心两难一句(理想vs现实/仁慈vs铁腕…)",'
    '"characters":[{"name":"角色名","voice":"声口","stance":"立场/与主角关系","stake":"他在主角的抉择里会失去/得到什么"}],'
    '"crossroads":[{"title":"场景标题","summary":"一次重大道德抉择的情境一句","kind":"仁义vs现实/守诺vs背叛/牺牲谁",'
    '"good":"良知/正道的选项文本","hard":"现实/冷酷的选项文本","on_stage":["在场角色"]}],'
    '"light_end":"光明结局一句(高信任)","gray_end":"灰色结局一句(中)","dark_end":"黑暗结局一句(低信任)",'
    '"intro":[{"title":"场景标题","summary":"立局/抛出困境梗概一句","on_stage":["在场角色"]}]}'
    '　铁律：每个 crossroads 都是真两难，good/hard 各有代价，别有明显正确答案。')

RAISING_SCHEMA = (
    '{"concept":"核心卖点一句","theme":"主题一句","stage":"舞台一句(学院/宗门/王宫…)",'
    '"protagonist":{"name":"被培养者名","desc":"出身与目标一句","voice":"声口"},'
    '"mentor":{"name":"培养者/导师名(可空)","voice":"声口"},'
    '"stats":[{"name":"属性名(如 学识/体魄/魅力，2~3个)","desc":"含义","ending":"该属性练到顶时的专属结局一句"}],'
    '"rounds":[{"title":"场景标题","summary":"某一阶段/回合的培养情境一句","on_stage":["在场角色"]}],'
    '"common_end":"各属性都平平时的平凡结局一句",'
    '"intro":[{"title":"场景标题","summary":"开端梗概一句","on_stage":["在场角色"]}]}'
    '　铁律：stats 给 2~3 个有张力的属性，各有专属结局；rounds 是可投入不同属性的培养阶段。')

PUZZLE_SCHEMA = (
    '{"concept":"核心卖点一句","theme":"主题一句","stage":"舞台一句(密室/古墓/废弃设施/异空间…)",'
    '"protagonist":{"name":"主角名","desc":"为何被困/进入一句","voice":"声口/内心独白"},'
    '"goal":"最终要达成什么(逃出/取得宝物/揭开真相)一句",'
    '"puzzles":[{"title":"场景标题","summary":"一个谜题/机关房间的情境与线索一句","clue":"解法关键","on_stage":["在场角色"]}],'
    '"truth":"空间/事件背后的真相一句","win_end":"通关/逃出结局一句","trap_end":"失败/被困结局一句",'
    '"intro":[{"title":"场景标题","summary":"进入/被困梗概一句","on_stage":["在场角色"]}]}'
    '　铁律：谜题靠观察与线索可解(公平)；关键道具藏在某处，需选择搜寻(有代价)。')

HORROR_SCHEMA = (
    '{"concept":"核心卖点一句","theme":"主题一句","stage":"舞台(废弃医院/山村/太空站…)一句",'
    '"protagonist":{"name":"主角名","desc":"处境一句","voice":"第一人称恐惧/内心独白特征"},'
    '"threat":{"name":"威胁/怪物名","nature":"本质一句","rule":"它的行动规律/弱点(给玩家可利用的规则)"},'
    '"companions":[{"name":"同伴名","voice":"声口","fate":"可能的下场"}],'
    '"truth":"恐怖背后的真相一句","survive_end":"生还结局一句","bad_end":"惨死结局一句",'
    '"intro":[{"title":"场景标题","summary":"进入险境梗概一句","on_stage":["在场角色"]}],'
    '"explore":[{"title":"场景标题","summary":"探索/遭遇梗概一句(渐强的恐惧)","on_stage":["在场角色"]}]}')

VN_BIBLE_SCHEMA = (
    '{'
    '"concept":"核心卖点一句",'
    '"theme":"全作主题一句(隐于戏中、各线殊途同归)",'
    '"stage":"舞台设定一句(校园/都市奇幻/…)",'
    '"protagonist":{"name":"主角名","desc":"主角处境一句","voice":"主角声口/内心独白特征"},'
    '"heroines":[{"name":"女主名","archetype":"萌点原型(傲娇青梅/温柔学姐/病弱/元气…)",'
    '"appearance":"外貌一句(含标志特征)","voice":"说话方式/语尾/称呼等可辨识特征",'
    '"core":"公开人设之下的真实内核",'
    '"background":"成长背景与社会人际关系(家庭结构/朋友/职场/旧识,一句)","life":"人生重大经历或转折事件(塑造她的那件事)",'
    '"wound":"核心创伤/最深的痛点(各女主务必互不雷同,别都用亲人去世;可在 背叛/理想破灭/被抛弃/身份枷锁/家庭控制/自我否定/愧疚 等不同母题里取)",'
    '"knife":"她这条线最催泪的一刀(一个让读者心碎的真相/失去/错过瞬间,把前面的温情回看成伏笔)",'
    '"keepsake":{"item":"她唯一的核心信物(名+材质,如 黑檀木八音盒/银壳怀表)","detail":"标志细节或刻字(全线固定不变)","owner":"归属与来历(哪位家人/旧人之物/如何到她手)","damage":"损坏或求修的原因"},'
    '"secret":"个别线才揭开的秘密/心结",'
    '"setup":"共通线就要埋下、关于她的一个钩子/伏笔(为她线的转做铺垫)",'
    '"turn":"她线【転】要揭开的真相/反转一句(要能重新解释之前的细节，是这条线的心脏)",'
    '"branch":"分歧点玩家选择她时的具体行动一句","true_end":"True End 走向一句(回收 setup、给更深一层的释然)",'
    '"good_end":"Good End 走向一句(在一起但比 True 浅一层、留一丝遗憾)","bad_share":"通用 Bad End 一句",'
    '"choice":{"prompt":"她线【転】处对她真相的一次关键抉择的情境提示","good":"看见并接纳她真实自我的选项文本","poor":"退缩/回避/只看表面的选项文本"}}],'
    '"relations":[{"who":["角色A名","角色B名"],"type":"两人关系(旧识/青梅/师徒/对头/血亲/同事/暗恋/宿敌/陌生等)","note":"关系细节与张力一句","status":"故事开始时的状态:已认识则写明渊源,素不相识则写陌生(待剧情中相识)"}],'
    '"branch_prompt":"分歧点呈现给玩家的选择提示语",'
    '"common":[{"title":"场景标题","summary":"该场剧情梗概一句(立世界/某女主差异化登场并埋钩子)","on_stage":["在场角色名"]}],'
    '"routes":{"女主名":[{"title":"场景标题","summary":"剧情梗概一句","on_stage":["在场角色名"]}]}'
    '}')

# 科学ADV(时间循环)专属 schema：沿用 heroines key 保持下游兼容，但字段全是"关键人物/世界线"语义(非恋爱萌点)。
SCIFI_SCHEMA = (
    '{'
    '"concept":"核心卖点一句(突出时间/因果/拯救)","theme":"主题一句","stage":"舞台设定一句",'
    '"protagonist":{"name":"主角名","desc":"主角处境与他要改变的那件事一句","voice":"理性带情感的内心独白特征"},'
    '"time_mechanic":"改变过去的机制及其规则与代价一句(如:能向过去发短信,但每改一次记忆错乱加剧)",'
    '"heroines":[{"name":"关键人物名(主角要拯救/改变其命运的人)","archetype":"身份与对主角的意义(挚友/恋人/家人/恩人/对手…，不是恋爱萌点)",'
    '"appearance":"外貌一句","voice":"说话特征","core":"真实内核","background":"成长背景与社会关系","life":"人生重大经历",'
    '"wound":"核心创伤/困境(各人务必不同、别都失去亲人)","knife":"围绕TA命运或为救TA的代价里最痛的一刀",'
    '"keepsake":{"item":"与TA或时间机制相关的关键物件","detail":"标志细节","owner":"来历","damage":"损坏/异常"},'
    '"secret":"关于TA或这条世界线的秘密","setup":"共通线埋下的伏笔钩子",'
    '"turn":"这条世界线要揭开的残酷真相(要能重新解释前面的细节)",'
    '"branch":"分歧点主角选择拯救/改变TA命运的具体行动一句",'
    '"true_end":"打破循环、看穿因果、救成TA的真结局","good_end":"救成但有代价或遗憾的结局","bad_share":"陷入循环/世界崩坏的通用 Bad End",'
    '"choice":{"prompt":"転处的关键抉择情境","good":"看穿真相/正确的选项","poor":"重蹈覆辙/逃避的选项"}}],'
    '"relations":[{"who":["角色A名","角色B名"],"type":"两人关系(挚友/同伴/对头/血亲/旧识/陌生等)","note":"关系细节与张力","status":"故事开始时状态:已认识则写明,素不相识写陌生"}],'
    '"branch_prompt":"分歧点呈现给玩家的提示(你想先拯救谁/先改变哪条线)",'
    '"common":[{"title":"场景标题","summary":"梗概一句","on_stage":["在场角色名"]}],'
    '"routes":{"关键人物名":[{"title":"场景标题","summary":"梗概一句","on_stage":["在场角色名"]}]}'
    '}')

# 线性主线 schema：一条主线贯穿，沿途选择点(影响好感·可引小分支再合并)，按好感/真相分多结局。
LINEAR_SCHEMA = (
    '{'
    '"concept":"核心卖点一句","theme":"主题一句","stage":"舞台一句",'
    '"protagonist":{"name":"主角名","desc":"处境一句","voice":"声口/内心独白特征"},'
    '"vars":[{"name":"好感.女主名(每位女主一个)","desc":"该好感的含义"}],'
    '"heroines":[{"name":"女主名","archetype":"原型","appearance":"外貌一句","voice":"声口/称呼特征(平等相处，不卑微)",'
    '"core":"真实内核","background":"成长背景与社会关系","wound":"核心创伤(各女主不同)","knife":"她相关最催泪/最痛的一刀",'
    '"keepsake":{"item":"核心信物","detail":"刻字/标志","owner":"来历","damage":"损坏/求修原因"},'
    '"secret":"秘密","setup":"主线前段埋的钩子","turn":"关于她的真相反转(各女主机理不同)","true_end":"她的圆满结局","good_end":"她的次优结局"}],'
    '"relations":[{"who":["A","B"],"type":"关系","note":"张力","status":"开始时已识/陌生"}],'
    '"supporting":[{"name":"配角名","role":"身份","desc":"简介","voice":"声口"}],'
    '"main":[{"title":"场景标题","summary":"该主线场剧情一句","on_stage":["在场角色"],'
    '"choice":{"prompt":"选择提示(可空——非选择点则不给choice)","options":[{"text":"选项文本","fx":"好感.某女主 +N 或 flag.X = true(可空)","branch":"小分支名(可空——填了则此选项引出该小分支，分支末尾自动合并回主线)"}]}}],'
    '"branches":{"小分支名":[{"title":"分支场标题","summary":"分支剧情一句(末尾会合并回主线)","on_stage":["在场角色"]}]},'
    '"endings":[{"id":"true女主名/真相/bad 等英数id","cond":"达成条件如 好感.星澪 >= 70 (bad 留空作兜底)","summary":"结局走向与情感落点一句"}]'
    '}')

# 层2·事件大纲 schema：给每场标"叙事功能"，并设计一张贯穿全剧的伏笔表(埋设场→回收场)。
OUTLINE_SCHEMA = (
    '{'
    '"foreshadows":[{"id":"F1","what":"一处具体的伏笔(某物/某句话/某疑点/某细节)","plant":"埋设场景id(如 共通线/02)","payoff":"回收场景id(必须在 plant 之后,优先放 転/危机/急/真相/结局)"}],'
    '"scenes":{"场景id":{"function":"本场叙事功能(邂逅/埋伏笔/推进关系/制造矛盾/误会/揭真相/转折/回收伏笔/高潮/日常过场,可多个)","plant":["本场要埋下的伏笔id"],"payoff":["本场要回收的伏笔id"]}}'
    '}')

# 节拍 → 戏剧职能（融合 起承転結 / 故事圈 / Save the Cat / McKee 价值转向）。
# value=本场关系值应朝哪转；intensity=强度(1低~5爆)。每场都必须"转"一次，不能只交代信息。
BEAT_ROLE = {
    # —— 共通线（ki/shō：立世界+各女主初遇+埋钩子）——
    "开场": ("起·立主角处境与世界、点出主题，3 句内进入情境；给主角一个'救猫'式讨喜瞬间", "现状→被打破的预感", 2),
    "邂逅": ("承·某位女主差异化登场，给她一个记忆点，并**埋一个关于她的小钩子/谜（setup）**留待她线回收", "陌生→好奇/微妙", 2),
    "日常": ("承·轻写相处累积质感，点到为止，别注水；仍要让关系值微动", "平→略近", 1),
    "分歧": ("転→选择·一个小事件打破日常，把玩家推到必须选择陪谁的岔路口（branch）", "日常→抉择压力", 3),
    # —— 个别线（起承転結 / 故事圈）——
    "序": ("起/Go·进入她的世界，第一次真正独处，关系定调，亮出她'想要'什么", "试探→破冰", 2),
    "破": ("承/Fun&Games·靠近与心动，相处升温；穿插一次小误会或心防，别一帆风顺", "升温↗（含一次小挫）", 3),
    "転": ("**転（全线的心脏）**·揭开她伪装下的秘密/真相，反转'我'与玩家对她的理解；此处放关键抉择——看见她的真实 还是 退缩", "假性亲密→真相冲击", 4),
    "危机": ("All-Is-Lost·真相的代价/外部障碍爆发，关系跌到至暗，旧方式失效", "↓至暗", 4),
    "急": ("結/高潮·情感爆发与最终抉择（告白/守护/放手），兑现全线主题，导向结局", "至暗→爆发逆转", 5),
    "结局": ("ketsu·余韵收束，落定主题与人物之变（True 给更深一层的'转'与释然/Bad 给遗憾）", "尘埃落定", 3),
    # —— 关系推进的连接组织（治"入线突兀/太短"）——
    "契机": ("催化·给一个**具体事件/理由**让两人开始走近(委托/同社团/偶遇困境/共同秘密)——让'靠近'有动机，不是凭空", "陌生→有了交集", 3),
    "过渡": ("桥段·把上一拍自然带到下一拍的短场，交代时间/处境变化，别硬切", "平稳推进", 2),
    "升温": ("Fun&Games·一次相处让好感与默契实打实升一格(一个心动瞬间/一句越界的话/一次并肩)", "更近一步↗", 3),
    "误会": ("挫折·一次误解或心防，让关系回落、制造张力，别一帆风顺", "↓回落/紧绷", 3),
    "和解": ("修复·袒露真心化解误会，关系比之前更进一层", "↓→↑更近", 3),
    # —— 侦探推理 ——
    "案发": ("开局·抛出命案/谜题，立钩子与利害，介绍现场", "平静→骤变", 4),
    "勘查": ("现场勘查·建立疑点与初始线索，引出嫌疑人", "未知→疑窦", 3),
    "取证": ("调查·从某个来源(物证/口供/现场/记录)挖出一条线索，或让嫌疑人露破绽", "信息累积", 2),
    "推理": ("推理·把线索串起来锁定矛盾与动机，逼近真相", "拼图收束", 3),
    "指认": ("指认·无法反悔的关键抉择，指认真凶", "全押一注", 5),
    "判定": ("判定·依线索与指认裁定结局(过场)", "尘埃落定前", 3),
    # —— 恐怖生存 ——
    "进入": ("开局·进入险境，立规则与不安，断退路", "日常→失常", 3),
    "探索": ("探索·渐强的恐惧，理智增减/搜寻道具，威胁逼近", "↓不安加剧", 3),
    "遭遇": ("高潮·与威胁正面对峙，生死抉择", "至暗对决", 5),
    # —— 多线抉择 / 养成 / 解谜 ——
    "抉择": ("真两难·一次有代价、无明显对错的重大抉择，群像因你的选择而动", "良知↔现实拉扯", 4),
    "终局": ("终局·所有抉择/进度在此结算，导向结局", "尘埃落定前", 4),
    "回合": ("培养·投入某一方向，属性此消彼长，见被培养者一段成长", "积累↗", 2),
    "考核": ("考核·多年培养见真章，按所长分流", "见真章", 4),
    "谜题": ("解谜·观察线索、解开机关，渐进逼近核心；可搜寻关键道具", "推进↗/疑窦", 3),
    "最终": ("最终关·最后一道谜题/出口，决定通关与否", "全押一注", 5),
}


def beat_brief(beat):
    return BEAT_ROLE.get(beat, ("推进剧情、累积情感", "略变", 2))


# 长度档 → 场数规模（治"太短"）。galgame 用富节拍展开；其它类型按倍率放大场数。
LENGTH_PROFILE = {
    "短篇": {"common_daily": 1, "route_warm": 2, "route_daily": 1, "mult": 1.0},
    "中篇": {"common_daily": 2, "route_warm": 3, "route_daily": 2, "mult": 1.6},
    "长篇": {"common_daily": 3, "route_warm": 6, "route_daily": 4, "mult": 2.6},
    "巨制": {"common_daily": 5, "route_warm": 10, "route_daily": 7, "mult": 3.6},
}


def _galgame_beatsheet(heroines, length):
    """galgame 富节拍 beat-sheet：共通线(开场+每女主邂逅+日常+每女主升温→分歧)；
    个别线(序→契机→升温×k→日常×d→误会→和解→転→危机→急)。修'入线突兀'与'太短'。"""
    p = LENGTH_PROFILE.get(length, LENGTH_PROFILE["中篇"])
    common = [{"type": "开场"}]
    for h in heroines:
        common.append({"type": "邂逅", "hero": h})
    for _ in range(p["common_daily"]):
        common.append({"type": "日常"})
    for h in heroines:
        common.append({"type": "升温", "hero": h, "pre": True})   # 分歧前先和每位女主升一次温
    common.append({"type": "分歧"})
    route = [{"type": "序"}, {"type": "契机"}]
    for _ in range(p["route_warm"]):
        route.append({"type": "升温"})
    for _ in range(p["route_daily"]):
        route.append({"type": "日常"})
    route += [{"type": "误会"}, {"type": "和解"}, {"type": "転"}, {"type": "危机"}, {"type": "急"}]
    return common, route


def _gen_clients(args):
    cfg = nvlib.load_keys()
    planner = args.planner or nvlib.conf("models", "reporter", "openai")
    # VN 正文默认走 openai 最强模型（vn_writer），deepseek 退为润色专用
    writer = args.writer or nvlib.conf("models", "vn_writer", "") or nvlib.conf("models", "writer", "deepseek")
    pc, pm = nvlib.client_for(cfg, planner)
    wc, wm = nvlib.client_for(cfg, writer)
    return (pc, pm, planner), (wc, wm, writer), cfg


def _api_args(**kw):
    """构造一个完整的 gen args Namespace（供 studio 向导调用 cmd_gen）。"""
    import argparse as _ap
    d = dict(premise="", gametype="galgame恋爱", setting="", title="", heroines="",
             genre="galgame视觉小说", tone="", innovate="medium", common=4, per_route=5,
             endings="3", route="", scene="", planner="", writer="", plan_only=False,
             from_bible=False, regen_plan=False, dial="", variants=1, dir="", force=False,
             changed=False, cast=None, length_vn="中篇")
    d.update(kw)
    return _ap.Namespace(**d)


def gen_names(n, gender="", gametype="galgame恋爱", setting="", premise="", kind="char"):
    """批量起名（writer=deepseek）。kind: char 人名 / title 书名 / place 地名。返回字符串列表。"""
    n = max(1, min(int(n or 10), 40))
    cfg = nvlib.load_keys()
    wc, wm = nvlib.client_for(cfg, nvlib.conf("models", "writer", "deepseek"))
    what = {"char": "人物名(姓+名)", "title": "书名", "place": "地名/势力名"}.get(kind, "名字")
    g = f"性别倾向：{gender}；" if gender else ""
    sysp = "你是贴合题材语域的起名器。只输出 JSON 字符串数组，不要任何解释或编号。"
    user = (f"为一部【{gametype}】（世界背景：{setting or '不限'}；一句话设定：{premise or '不限'}）"
            f"生成 {n} 个**互不重复、贴合该类型与背景语域、不出戏**的{what}。{g}"
            f"只输出 JSON 数组，如 [\"示例一\",\"示例二\"]。")
    raw = nvlib.chat(wc, wm, sysp, user, temperature=0.95)
    arr = nvlib.extract_json(raw, kind="array") or []
    out, seen = [], set()
    for x in arr:
        s = str(x).strip().strip("\"'　 ")
        if s and s not in seen:
            seen.add(s); out.append(s)
    return out[:n]


def _load_presets(gname):
    name, gtext = genrelib.load_preset(gname)
    trs = tropeslib.load_genre_tropes(gname)
    trope_text = "\n".join(f"- {k}：{v.splitlines()[0] if v else ''}" for k, v in list(trs.items())[:8])
    stext = ""
    sp = os.path.join(HERE, "structures", "galgame结构.md")
    if os.path.exists(sp):
        stext = open(sp, encoding="utf-8").read()
    return (name or gname), (gtext or ""), trope_text, stext


def _ensure_keepsakes(bible, pcli, premise):
    """确定性兜底：planner 常漏填 keepsake → 为缺失的女主各补一件 canonical 信物，写回 bible。"""
    hs = [h for h in bible.get("heroines", []) if h.get("name") and not h.get("keepsake")]
    if not hs:
        return
    pc, pm, _ = pcli
    desc = "\n".join(f"- {h['name']}：setup={h.get('setup','')}｜turn={h.get('turn','')}｜secret={h.get('secret','')}" for h in hs)
    ex = hs[0]["name"]
    user = (f"一部 galgame（设定：{premise}）。为下列每位女主各锚定**唯一一件核心信物**——一件贯穿全线的旧物，"
            f"承载她与某位家人的记忆，须与她的 setup/turn 吻合：\n{desc}\n\n"
            f"每件给四项：item(名+材质)、detail(标志细节，刻字非必须)、owner(来历 + 相关人在世或已故，一次定死)、damage(损坏/求修原因)。"
            f"**多位女主的信物来源务必分散、别雷同**：别都是『已故亲人遗物 + 刻字』；可在 在世亲人之物／恋人或友人所赠／自己多年珍藏／职业信物／偶得旧物／自制之物 之间各取不同。"
            f'严格只输出 JSON 对象，key 为女主名：{{"{ex}":{{"item":"…","detail":"…","owner":"…","damage":"…"}}}}')
    raw = nvlib.chat(pc, pm, "你是 galgame 企划，只输出 JSON。", user, temperature=0.7)
    ks = nvlib.extract_json(raw, kind="object") or {}
    for h in bible.get("heroines", []):
        v = ks.get(h.get("name"))
        if v and not h.get("keepsake"):
            h["keepsake"] = v


def gen_bible(args, pcli):
    pc, pm, pname = pcli
    heroines = [h.strip() for h in (args.heroines or "").split(",") if h.strip()]
    gname, gtext, trope_text, struct_text = _load_presets(args.genre or "galgame视觉小说")
    sname, settext = load_setting(getattr(args, "setting", "") or DEFAULT_SETTING)
    gt = getattr(args, "gametype", "") or "galgame恋爱"
    ctx = (f"【一句话设定】{args.premise}\n【世界背景】{sname}\n【基调】{args.tone or '贴合该背景'}\n\n"
           f"【背景设定层(世界/语域/意象，据此设计 stage 与角色)】\n{settext[:1800]}\n\n")
    cast = getattr(args, "cast", None)
    if cast:
        rows = []
        for c in cast:
            if not c.get("name"):
                continue
            bits = [c["name"]]
            if c.get("gender"):
                bits.append(c["gender"])
            if c.get("age"):
                bits.append(f"{c['age']}岁")
            if c.get("occupation"):
                bits.append(c["occupation"])
            if c.get("role"):
                bits.append("身份:" + c["role"])
            extra = ("　" + c["notes"]) if c.get("notes") else ""
            rows.append(f"  - {('·'.join(bits))}{extra}")
        if rows:
            ctx += ("【必须使用以下用户指定角色】(保留其姓名/性别/年龄/职业等设定，围绕他们设计；"
                    "按本类型把他们安排成合适角色——galgame→主角/女主，侦探推理→侦探/嫌疑人，恐怖生存→主角/同伴；"
                    "未填字段你可合理补全，可再增补必要的次要角色，但**已给的名字绝不能改**)：\n" + "\n".join(rows) + "\n\n")
    if gt == "侦探推理":
        user = (ctx + f"设计一部【侦探推理】互动剧本：序章(案发) {args.common} 场、调查取证 {args.per_route} 场，"
                f"3~4 名嫌疑人(仅一人真凶)。\n**结构铁律**：①线索多入口(物证/口供/现场/记录)、指认窄出口；"
                f"②每条嫌疑线给动机+不在场说辞；真凶线索要能闭环；③用『三线索法则』——别让破案只靠单一关键线索；"
                f"④红鲱鱼只挂无辜者(他们另有不可告人但无关命案的隐情)；⑤结局：指认正确且线索充分→真相，指认错→误判，"
                f"线索不足→悬案。\n严格输出 JSON：\n{DETECTIVE_SCHEMA}")
    elif gt == "恐怖生存":
        user = (ctx + f"设计一部【恐怖生存】互动剧本：进入险境 {args.common} 场、探索遭遇 {args.per_route} 场。\n"
                f"**结构铁律**：①第一人称、渐强恐惧、克制留白胜过血浆；②威胁要有**可被玩家利用的行动规律/弱点**(threat.rule)；"
                f"③探索中理智(sanity)随惊吓增减、可搜寻关键道具(代价是理智)；④结局：拿到关键道具拼死逃→生还，"
                f"保住理智窥见真相→真相，否则→惨死；⑤同伴可有不同下场。\n严格输出 JSON：\n{HORROR_SCHEMA}")
    elif gt == "多线抉择":
        user = (ctx + f"设计一部【群像道德抉择】互动剧本：序章 {args.common} 场、重大抉择 {args.per_route} 场。\n"
                f"**结构铁律**：①一条主线、若干**真两难**的重大抉择(理想vs现实/仁慈vs铁腕/牺牲谁)，每次抉择都有代价、无明显正确答案；"
                f"②群像角色各有立场，会因主角抉择而失去或得到；③信任/良知是隐性标尺，累积决定终局；"
                f"④结局：高→光明、中→灰色、低→黑暗，都要可信不脸谱。crossroads 给齐 good/hard 选项。\n严格输出 JSON：\n{CHOICES_SCHEMA}")
    elif gt == "养成模拟":
        user = (ctx + f"设计一部【养成育成】互动剧本：序章 {args.common} 场、培养回合 {args.per_route} 场，2~3 个属性。\n"
                f"**结构铁律**：①每回合玩家可投入不同培养方向(对应不同属性)；②属性此消彼长，资源/时间有限；"
                f"③结局按**练到顶的属性**分支(每属性一个专属结局)+一个'样样平平'的平凡结局；④被培养者要有成长弧与心声。"
                f"stats 给 2~3 个有张力的属性各配专属结局。\n严格输出 JSON：\n{RAISING_SCHEMA}")
    elif gt == "文字解谜":
        user = (ctx + f"设计一部【解谜冒险】互动剧本：进入 {args.common} 场、谜题房 {args.per_route} 场。\n"
                f"**结构铁律**：①谜题靠观察与线索**可公平推解**，别靠运气；②每个房间给情境+线索+解法关键；"
                f"③关键道具藏在某处，需主动搜寻(有代价/风险)；④结局：拿到关键道具+进度足→通关/逃出，"
                f"进度足窥真相→真相，否则→困住。\n严格输出 JSON：\n{PUZZLE_SCHEMA}")
    elif gt == "科学ADV":
        length = getattr(args, "length_vn", "") or "中篇"
        cb, rb = _galgame_beatsheet(heroines or ["关键人物甲", "关键人物乙"], length)
        args.common, args.per_route = len(cb), len(rb)
        cbeats = "→".join((b["type"] + ("·" + b["hero"] if b.get("hero") else "")) for b in cb)
        rbeats = "→".join(b["type"] for b in rb)
        user = (ctx + f"⚠️**这不是恋爱游戏**。关键人物是主角在时间循环里要拯救/改变命运的人(挚友/家人/恩人等)，**不是攻略的恋爱对象**；严禁套用『傲娇室友/温柔咖啡店员』这类恋爱萌点模板，必须紧扣上面一句话设定里的**具体人物(如挚友)和具体事件(如坠楼)**。\n\n"
                f"【关键人物/可拯救对象/世界线锚点】{('、'.join(heroines)) or '由你紧扣上面一句话设定来设计 2-3 个——就是主角拼命想拯救或改变其命运的人(优先用设定里点名的人，如挚友本人)'}\n【篇幅】{length}\n"
                f"设计一部【科学ADV·时间循环】互动剧本(参考《命运石之门》)。\n"
                f"故事骨架：主角的日常 → 一次异变让他获得改变过去的能力(短信/装置/超常能力，须有明确规则与代价) → 为拯救某人反复尝试、世界线随之变动 → 以为成功却付出残酷代价 → 看穿因果真相 → 打破死循环。\n"
                f"**共通线按这些节拍依次各写一场**(共 {len(cb)} 场)：{cbeats}\n  开场=立主角日常与世界、点出那个想守护的人或日常；邂逅·X=让关键人物X登场并埋下异变/伏笔钩子；升温=主角与X的羁绊加深 + 时间线索累积；分歧=时间机制触发，被迫在『救谁/改不改过去』间抉择。\n"
                f"**每条线(=围绕一个关键人物的一次拯救尝试/一条世界线，共 {len(rb)} 场)**：{rbeats}\n  序=进入这条世界线的尝试；契机=找到改变命运的方法；升温=以为要成功的短暂希望与温情；転=揭残酷真相与代价(救A害B/因果闭环/越改越糟)；危机=世界线崩坏或循环锁死；急=最终抉择，打破循环或承受结局。\n"
                f"**结构铁律**：①时间机制要自洽、有规则有代价，全程不破例；②每条线的拯救都有未曾预料的代价(这是痛点)；③转(turn)揭真相要能重新解释前面的细节(回看皆伏笔)；④keepsake=触发/承载时间变动的关键物件(如能发往过去的手机)，贯穿全程；⑤True End=看穿因果、打破死循环、回收所有伏笔；⑥各关键人物的 wound/创伤母题务必互不雷同，别都写『失去亲人』。\n"
                f"**每个关键人物给齐**：archetype(身份与对主角的意义)/appearance/voice/core/background/life/wound/knife(围绕TA的命运或为救TA的代价)/secret/setup/turn(这条世界线的残酷真相)/keepsake/branch/true_end/good_end/bad_share/choice。\n"
                f"**设计角色关系网 relations**：列出主角/各关键人物/配角两两之间的关系与开始时状态(谁本就认识·什么渊源／谁素不相识)，别默认所有人互相认识。\n"
                f"routes 的 key 必须正好是关键人物名，每线场数对齐上面节拍数。**严格输出 JSON**：\n{SCIFI_SCHEMA}")
    elif gt == "线性主线":
        length = getattr(args, "length_vn", "") or "中篇"
        nmain = {"短篇": 10, "中篇": 16, "长篇": 24, "巨制": 32}.get(length, 16)
        hs = heroines or ["女主甲", "女主乙"]
        user = (ctx + f"【女主阵容】{('、'.join(hs))}\n【篇幅】{length}\n"
                f"设计一部【线性主线】恋爱 AVG（情感推进可参考《可塑性记忆》《命运石之门》的细腻与张力）。\n"
                f"**结构（务必照此）**：一条**主线贯穿全程**(序→各女主登场→交替相处发展→真相→危机→高潮→结局)，约 {nmain} 场，所有玩家走同一条主线；"
                f"沿途布置**多个选择点**(平均每 1~2 场一个，共 5~9 个)，选项用 `好感.<女主名> +N` **影响各女主好感**、决定后续走向；"
                f"其中 2~4 个选择**引出小分支**(branch：1~2 场不同剧情)，但**分支末尾自然合并回主线**(别永久分流)；"
                f"结局按累积好感/真相分：每位女主一个 True 结局(好感达阈值)、可加一个真相结局、一个 Bad(兜底)。\n"
                f"**铁律**：①主角与女主**平等相处**(女主直呼主角名、有主见，绝不卑微称'主人')；②各女主 wound/turn 母题互不雷同；"
                f"③信物锚定唯一、贯穿；④选择点要是有分量的抉择(陪谁/信不信/救不救)，不同选择真的导向不同好感与小分支；"
                f"⑤vars 列出每位女主的好感变量(好感.<女主名>)。\n"
                f"main 每场给 title/summary/on_stage；选择点的场再给 choice{{prompt,options[{{text,fx,branch}}]}}(非选择点不给 choice)；"
                f"branches 给小分支场；endings 给 id(含女主名或'真相'/'bad')/cond/summary。\n"
                f"**硬性要求**：①main **必须接近 {nmain} 场**(别只给几场，要把主线铺够)；②**选择点不少于 6 个**(每个 2~3 选项)；"
                f"③cond 只能是**变量表达式**：女主结局用 `好感.<女主名> >= 阈值`，真相/特殊结局用 `flag.<名> == true`，**并确保至少一个选项的 fx 设置过该 flag**(写成 `flag.<名> = true`)，bad 的 cond 留空作兜底；别把 cond 写成自然语言句子。\n严格输出 JSON：\n{LINEAR_SCHEMA}")
    elif gt == "穿越爽文":
        length = getattr(args, "length_vn", "") or "中篇"
        cb, rb = _galgame_beatsheet(heroines or ["红颜甲", "红颜乙"], length)
        args.common, args.per_route = len(cb), len(rb)
        cbeats = "→".join((b["type"] + ("·" + b["hero"] if b.get("hero") else "")) for b in cb)
        rbeats = "→".join(b["type"] for b in rb)
        user = (ctx + f"【红颜/重要伙伴/对手(可攻略或结盟的关键角色)】{('、'.join(heroines)) or '由你设计 2-3 位(红颜知己/并肩伙伴/劲敌)'}\n【篇幅】{length}\n"
                f"设计一部【穿越/重生爽文】互动剧本。\n"
                f"故事骨架：主角穿越/重生到新世界(或回到过去)→觉醒金手指(系统/前世记忆/逆天功法)→**扮猪吃虎、步步打脸逆袭**、实力与威望节节攀升→在不同红颜/势力/路线间分歧→各线高潮决战封神。\n"
                f"**共通线按节拍**(共 {len(cb)} 场)：{cbeats}\n  开场=穿越/重生开局立处境与金手指；邂逅·X=引入关键角色X(红颜/伙伴/对头)；升温=一次扮猪吃虎的小打脸+羁绊累积+实力初显；分歧=在'跟谁走/走哪条路'间抉择。\n"
                f"**每条线**(共 {len(rb)} 场)：{rbeats}\n  序=进入这条路线；契机=结盟/定情/立目标；升温=连环打脸逆袭、爽点密集；転=揭一个反转(身世/阴谋/对手真面目)；危机=强敌压境/至暗；急=高潮决战、扬眉吐气封神。\n"
                f"**结构铁律**：①金手指有规则有成长(别一开始无敌)；②每场要有**爽点**(打脸/扮猪吃虎/绝境翻盘/扬眉吐气)，节奏快、不拖泥带水；③打脸要先抑后扬、铺垫到位才爽；④反派/对手要立得住，不是纸片人；⑤红颜线讲清动机，别工具化。\n"
                f"**关键角色给齐**：archetype(身份与对主角意义)/appearance/voice/core/background/wound/keepsake(可为金手指载体或定情信物)/secret/setup/turn/branch/true_end/good_end/bad_share/choice。\n"
                f"**设计角色关系网 relations**：主角/各红颜/对手/配角两两关系与初始状态(谁本就认识·什么渊源／谁素不相识)。\n"
                f"routes 的 key 必须正好是关键角色名。**严格输出 JSON**：\n{VN_BIBLE_SCHEMA}")
    else:
        innov = {"low": "", "medium": "在心动桥段/女主秘密/分支结构上做 2~3 处新意，别照抄模板。",
                 "high": "给一个高概念核心创意，颠覆同类一个习以为常的设定，但仍保持恋爱爽感。"}.get(args.innovate, "")
        length = getattr(args, "length_vn", "") or "中篇"
        cb, rb = _galgame_beatsheet(heroines or ["女主甲", "女主乙"], length)
        args.common, args.per_route = len(cb), len(rb)
        cbeats = "→".join((b["type"] + ("·" + b["hero"] if b.get("hero") else "")) for b in cb)
        rbeats = "→".join(b["type"] for b in rb)
        typedef = {
            "科学ADV": "本作是【科学ADV·时间循环】(参考《命运石之门》)：日常异变→主角发现可改变过去的机制(短信/装置/超常能力)→为救关键之人反复尝试、世界线随之变动→以为成功却付出残酷代价→看穿因果真相→打破死循环。heroines 字段在此诠释为【关键人物/可拯救对象/世界线锚点】；keepsake=触发时间变动的关键物件(如能发往过去的手机/某装置)；turn=该世界线的残酷真相(救A害B/因果闭环)；knife=为救TA付出的代价。共通线『邂逅·X』=引入关键人物X并埋异变钩子；『分歧』=时间机制触发，在『救谁/改不改过去』间抉择。烧脑、自洽、伏笔回收要狠。",
            "乙女恋爱": "本作是【乙女向恋爱】：主角『我』是女性，heroines 字段在此即【可攻略的男主们】，语域偏少女心动视角、各男主有不同魅力侧面与反差；其余结构同 galgame。",
            "纯爱催泪": "本作是【纯爱催泪/泣ゲー】：重在温暖日常细腻铺垫→命运(疾病/离别/牺牲/记忆)的重击→含泪释然。每条线的 knife 要足够痛、回收要催泪，但 True End 给治愈与希望(不是致郁)。",
        }.get(gt, "")
        user = (ctx + (f"【类型定调·务必遵循】{typedef}\n\n" if typedef else "")
                + f"【女主阵容】{('、'.join(heroines)) or '由你设计 2-3 位'}\n【篇幅】{length}\n{innov}\n"
                f"【galgame 形式规则】\n{gtext[:900]}\n\n【可用套路】\n{trope_text}\n\n"
                f"设计这部 galgame 的分支企划。\n"
                f"**共通线按这些节拍依次各写一场**(共 {len(cb)} 场，summary 对应该节拍；邂逅/升温·某女主=与她单独的铺垫场)：\n  {cbeats}\n"
                f"**每条女主线按这些节拍依次各写一场**(共 {len(rb)} 场)：\n  {rbeats}\n"
                f"节拍含义：契机=给两人开始走近的具体理由/事件；升温=相处升好感的心动场；误会→和解=一次挫折再修复；"
                f"転=揭女主 secret/真相并反转；急=高潮告白。**别跳步**——必先邂逅、有契机、几场升温，才进入转折与告白(不能陌生人秒变恋人)。\n"
                f"**结构铁律：**①各女主先在共通线差异化登场并各埋 setup 钩子；②True End 回收 setup、给更深释然；③各线归于同一 theme、内核可与人设错位、别脸谱；"
                f"④**每位女主必须锚定唯一核心信物 keepsake**——同一件旧物贯穿『共通线邂逅→她线求修/相处→结局回收』，形态/材质/刻字/归属/损坏一次定死，**严禁中途换成别的物件或改归属生死**；setup 与 turn 都应围绕这件信物展开；⑤各线『序/契机』承接共通线已建立的关系(共通线已认识、不是重新认识)，summary 别写成初次见面；"
                f"⑥每位女主给齐 background(成长背景+社会人际关系)/life(人生重大经历)/wound(核心创伤)/knife(她线最催泪的一刀)——人物要立体有来处，别只有萌点标签；"
                f"⑦**各女主的 wound/secret 母题必须互不雷同**：不要都写『亲人去世』，在 背叛/理想破灭/被抛弃/身份枷锁/家庭控制/自我否定/愧疚 等不同母题里各取其一，让每条线痛得不一样；"
                f"⑧每条线要有**真正痛的刀(knife)**——把前面铺的温情/日常，在 転/危机/急 处揭成『回看皆是伏笔』的泪点，敢虐、有代价、有遗憾，别一味甜；"
                f"⑨**全员差异化(防雷同·重要)**：各女主的【创伤母题】【信物来源】【家庭状况】【职业领域】【性格底色】必须彼此错开，**严禁套同一个模子**——"
                f"绝不要都写成『亲人去世+亲人遗物+遗物刻字』。信物来源在『在世亲人之物／恋人或友人所赠／自己珍藏多年／职业生涯信物／偶然得来的旧物／自制之物』之间分散，刻字非必须；"
                f"家庭在『父母在世但疏离／和睦却有压力／单亲／寄养／已和解』之间分散；创伤在『背叛／理想破灭／被抛弃／身份枷锁／愧疚／自我否定／错过』之间分散。每位女主像一个独立的人，不是换皮；"
                f"⑩**转折(turn)机理去重(关键)**：各女主线的【真相反转类型】不能同构——**绝不要都是『逝去亲人的遗物其实饱含爱/期望』**。在 身份反转／善恶错位／因果反转(你以为的因其实是果)／关系真相(你们的关系不是表面那样)／自我认知崩塌／隐藏的牺牲／被误读多年的善意／善意的谎言／加害者其实是受害者 等**不同性质的反转**里各取一种，让两条线的『恍然大悟』是不同种类的震撼，而非换个信物讲同一个'其实TA爱你'；"
                f"⑪**设计角色关系网 relations**：列出主要角色(主角/各女主/配角)**两两之间**的关系与故事开始时的状态——谁和谁本就认识(什么渊源)、谁和谁素不相识(待剧情中相遇)；别默认所有配角都互相认识，也别让本该陌生的两人一见面就熟。\n"
                f"**stage/女主/分歧/心动都落在『{sname}』背景里**。女主给齐 archetype/appearance/voice/core/secret/setup/turn/branch/true_end/good_end/bad_share/choice。"
                f"routes 的 key 必须正好是女主名，每线场数对齐上面节拍数。**严格输出 JSON**：\n{VN_BIBLE_SCHEMA}")
    raw = nvlib.chat(pc, pm, GEN_SYS_PLAN, user, temperature=0.75)
    bible = nvlib.extract_json(raw, kind="object")
    if not bible:  # planner 失败 → 退回 deepseek 再试一次
        cfg = nvlib.load_keys()
        dc, dm = nvlib.client_for(cfg, "deepseek")
        raw = nvlib.chat(dc, dm, GEN_SYS_PLAN, user, temperature=0.7)
        bible = nvlib.extract_json(raw, kind="object")
    bible = bible or {}
    if bible and gt in GAL_LIKE:
        try:
            _ensure_keepsakes(bible, pcli, args.premise)
        except Exception:
            pass
    return bible


def _hero_names(bible, args):
    names = [h.get("name") for h in bible.get("heroines", []) if h.get("name")]
    if names:
        return names
    return [h.strip() for h in (args.heroines or "莱,慧").split(",") if h.strip()]


def gen_outline(bible, specs, pcli):
    """层2·事件大纲：基于 bible + 全场清单，给每场标叙事功能，并设计一张贯穿伏笔表(埋→收)。
    返回 {foreshadows:[...], scenes:{id:{function,plant,payoff}}}。"""
    pc, pm, _ = pcli
    theme = bible.get("theme", "")
    hero_lines = []
    for h in bible.get("heroines", []):
        ks = h.get("keepsake") or {}
        ksi = ks.get("item", "") if isinstance(ks, dict) else str(ks)
        hero_lines.append(f"  - {h.get('name','')}：信物={ksi}｜钩子(setup)={h.get('setup','')}｜真相(turn)={h.get('turn','')}｜痛点(wound)={h.get('wound','')}｜刀(knife)={h.get('knife','')}")
    scene_lines = []
    for s in specs:
        scene_lines.append(f"  {s['id']}〔{s.get('title','')}〕[{s.get('beat','')}] {s.get('summary','')}")
    ids = [s["id"] for s in specs]
    user = (f"【主题】{theme}\n【女主与其信物/钩子/真相】\n" + "\n".join(hero_lines) +
            f"\n\n【全部场景(按此 id 引用)】\n" + "\n".join(scene_lines) +
            f"\n\n为这部 galgame 做**事件大纲(层2)**：\n"
            f"①设计 4~8 条**贯穿全剧的伏笔**——每条是一处具体的物/话/疑点(优先围绕各女主的 信物/setup/turn)，"
            f"指定 plant(埋设场id) 与 payoff(回收场id)；**payoff 必须在 plant 之后**，且尽量放在 転/危机/急/真相/结局；"
            f"每位女主至少有一条 setup→turn 的伏笔闭环。\n"
            f"②为**每个场景**标 function(叙事功能)，并把该场要埋/回收的伏笔 id 填进 plant/payoff。\n"
            f"plant/payoff 里的场景 id 必须取自上面给的清单。**严格输出 JSON**：\n{OUTLINE_SCHEMA}")
    raw = nvlib.chat(pc, pm, "你是互动剧本的结构/伏笔设计师，只输出 JSON。", user, temperature=0.6)
    o = nvlib.extract_json(raw, kind="object") or {}
    # 清洗：丢弃引用不存在场景的伏笔/条目
    idset = set(ids)
    fs = [f for f in o.get("foreshadows", []) if f.get("plant") in idset and f.get("payoff") in idset]
    sc = {k: v for k, v in (o.get("scenes", {}) or {}).items() if k in idset}
    return {"foreshadows": fs, "scenes": sc}


def build_specs(bible, args):
    """按游戏类型分派结构搭建器（DAG valid-by-construction）。"""
    gt = getattr(args, "gametype", "") or bible.get("_meta", {}).get("gametype", "galgame恋爱")
    if gt == "侦探推理":
        return _build_detective(bible, args)
    if gt == "恐怖生存":
        return _build_horror(bible, args)
    if gt == "多线抉择":
        return _build_choices(bible, args)
    if gt == "养成模拟":
        return _build_raising(bible, args)
    if gt == "文字解谜":
        return _build_puzzle(bible, args)
    if gt == "线性主线":
        return _build_linear(bible, args)
    return _build_galgame(bible, args)


def _fit(lst, n, mk):
    lst = list(lst or [])
    if len(lst) >= n:
        return lst[:n]
    return lst + [mk(i) for i in range(len(lst), n)]


def _build_detective(bible, args):
    """侦探推理：序章(案发)→调查(取证·线索累计)→推理→指认(无法反悔)→真相/误判/悬案。
    『线索多入口、指认窄出口』；真相结局需 指认正确 且 线索达阈值，呼应三线索法则。"""
    proto = bible.get("protagonist", {}).get("name", "侦探")
    suspects = [s.get("name") for s in bible.get("suspects", []) if s.get("name")] or ["嫌疑甲", "嫌疑乙", "嫌疑丙"]
    smap = {s.get("name"): s for s in bible.get("suspects", [])}
    culprit = next((s.get("name") for s in bible.get("suspects", []) if s.get("is_culprit")), suspects[0])
    intro = _fit(bible.get("intro", []), max(args.common, 1), lambda i: {"title": f"案发{i+1}", "summary": ""})
    invest = _fit(bible.get("investigation", []), max(args.per_route, 2), lambda i: {"title": f"调查{i+1}", "summary": ""})
    specs, thr = [], {}
    cn = len(intro)
    for i, sc in enumerate(intro):
        specs.append({"id": f"序章/{i+1:02d}", "route": "序章", "title": sc.get("title") or f"案发{i+1}",
                      "summary": sc.get("summary", ""), "beat": "案发" if i == 0 else "勘查",
                      "on_stage": sc.get("on_stage") or [proto] + suspects[:2], "fx": [], "heroine": None, "is_end": False,
                      "tail": [f"-> goto 序章/{i+2:02d}"] if i < cn - 1 else ["-> goto 调查/01"]})
    n = len(invest); cidx = {1} if n >= 3 else set()
    for i, sc in enumerate(invest):
        last = (i == n - 1)
        spec = {"id": f"调查/{i+1:02d}", "route": "调查", "title": sc.get("title") or f"调查{i+1}",
                "summary": sc.get("summary", ""), "beat": "取证", "on_stage": sc.get("on_stage") or [proto],
                "fx": [], "heroine": None, "is_end": False, "tail": []}
        if i in cidx and not last:
            nxt = f"调查/{i+2:02d}"
            spec["tail"] = ["* 这条线索，你打算：",
                            f"  - 彻查到底（耗时但全面） -> 线索.总 +2 -> goto {nxt}",
                            f"  - 先记下，赶去别处 -> 线索.总 +0 -> goto {nxt}"]
        else:
            spec["fx"] = ["线索.总 +1"]
            spec["tail"] = ["-> goto 推理/01"] if last else [f"-> goto 调查/{i+2:02d}"]
        specs.append(spec)
    linear = sum(1 for i in range(n) if i not in cidx)
    maxc = linear + (2 if cidx else 0)
    K = max(1, round(maxc * 0.7)); thr["线索"] = K
    specs.append({"id": "推理/01", "route": "推理", "title": "抽丝剥茧", "summary": "整理线索、锁定矛盾与动机",
                  "beat": "推理", "on_stage": [proto], "fx": [], "heroine": None, "is_end": False, "tail": ["-> goto 指认/01"]})
    opts = ["* 你指认谁是真凶？（一旦指认，无法反悔）"]
    for s in suspects:
        opts.append(f"  - 指认{s} -> goto " + ("推理/判定" if s == culprit else "结局/误判"))
    opts.append("  - 证据不足，结案存疑 -> goto 结局/悬案")
    specs.append({"id": "指认/01", "route": "指认", "title": "指认时刻", "summary": "",
                  "beat": "指认", "on_stage": [proto] + suspects, "fx": [], "heroine": None, "is_end": False, "tail": opts})
    specs.append({"id": "推理/判定", "route": "推理", "title": "真相判定", "summary": "",
                  "beat": "判定", "on_stage": [proto], "fx": [], "heroine": None, "is_end": False,
                  "tail": [f"? 线索.总 >= {K} -> goto 结局/真相", "-> goto 结局/误判"]})
    specs.append({"id": "结局/真相", "route": ENDING_ROUTE, "title": "真相大白", "summary": bible.get("truth", ""),
                  "beat": "结局", "on_stage": [proto, culprit], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/误判", "route": ENDING_ROUTE, "title": "误判·真凶逍遥", "summary": "指认有误或证据不足，真凶逃脱，留下隐患。",
                  "beat": "结局", "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/悬案", "route": ENDING_ROUTE, "title": "悬案", "summary": "线索不足，此案就此尘封。",
                  "beat": "结局", "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    return specs, thr


def _build_horror(bible, args):
    """恐怖生存：序(进入)→探索(理智增减·搜寻关键道具)→遭遇(高潮抉择)→生还/惨死/真相。"""
    proto = bible.get("protagonist", {}).get("name", "我")
    threat = bible.get("threat", {}).get("name", "那东西")
    intro = _fit(bible.get("intro", []), max(args.common, 1), lambda i: {"title": f"进入{i+1}", "summary": ""})
    explore = _fit(bible.get("explore", []), max(args.per_route, 2), lambda i: {"title": f"探索{i+1}", "summary": ""})
    specs, thr = [], {}
    cn = len(intro)
    for i, sc in enumerate(intro):
        specs.append({"id": f"序章/{i+1:02d}", "route": "序章", "title": sc.get("title") or f"进入{i+1}",
                      "summary": sc.get("summary", ""), "beat": "进入", "on_stage": sc.get("on_stage") or [proto],
                      "fx": ["理智.值 +100"] if i == 0 else [],  # 开局满理智，随探索消耗
                      "heroine": None, "is_end": False,
                      "tail": [f"-> goto 序章/{i+2:02d}"] if i < cn - 1 else ["-> goto 探索/01"]})
    n = len(explore); item_idx = max(0, min(n // 2, n - 2))   # 搜刮场不能是最后一场
    P, HEAVY = 12, 30                                          # 每场惊吓-12；冒险搜刮额外-30
    lc = n - 1                                                 # 非搜刮的探索场数(都扣理智)
    K = max(10, 100 - P * lc - HEAVY // 2); thr["理智"] = K   # 快速通过→理智≥K(真相)；冒险→<K(惨死/躲)
    for i, sc in enumerate(explore):
        last = (i == n - 1)
        spec = {"id": f"探索/{i+1:02d}", "route": "探索", "title": sc.get("title") or f"探索{i+1}",
                "summary": sc.get("summary", ""), "beat": "探索", "on_stage": sc.get("on_stage") or [proto, threat],
                "fx": [], "heroine": None, "is_end": False, "tail": []}
        nxt = "遭遇/01" if last else f"探索/{i+2:02d}"
        if i == item_idx:
            spec["tail"] = ["* 房间深处似乎有东西：",
                            f"  - 冒险搜刮（拿到关键道具，但极度惊吓） -> flag.关键道具 = true -> 理智.值 -{HEAVY} -> goto {nxt}",
                            f"  - 不冒险，快速通过（保住神智） -> 理智.值 +0 -> goto {nxt}"]
        else:
            spec["fx"] = [f"理智.值 -{P}"]
            spec["tail"] = [f"-> goto {nxt}"]
        specs.append(spec)
    specs.append({"id": "遭遇/01", "route": "遭遇", "title": "与它对峙", "summary": "最后的高潮，必须做出选择",
                  "beat": "遭遇", "on_stage": [proto, threat], "fx": [], "heroine": None, "is_end": False,
                  "tail": ["* 它就在眼前，你：",
                           "  - 用关键道具拼死逃出 -> goto 遭遇/判定逃",
                           "  - 躲进暗处屏息等待 -> goto 遭遇/判定躲"]})
    specs.append({"id": "遭遇/判定逃", "route": "遭遇", "title": "逃·判定", "summary": "",
                  "beat": "判定", "on_stage": [proto], "fx": [], "heroine": None, "is_end": False,
                  "tail": ["? flag.关键道具 == true -> goto 结局/生还", "-> goto 结局/惨死"]})
    specs.append({"id": "遭遇/判定躲", "route": "遭遇", "title": "躲·判定", "summary": "",
                  "beat": "判定", "on_stage": [proto], "fx": [], "heroine": None, "is_end": False,
                  "tail": [f"? 理智.值 >= {K} -> goto 结局/真相", "-> goto 结局/惨死"]})
    specs.append({"id": "结局/生还", "route": ENDING_ROUTE, "title": "生还", "summary": bible.get("survive_end", "九死一生，逃出生天。"),
                  "beat": "结局", "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/真相", "route": ENDING_ROUTE, "title": "真相", "summary": bible.get("truth", "保住神智，窥见了它背后的真相。"),
                  "beat": "结局", "on_stage": [proto, threat], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/惨死", "route": ENDING_ROUTE, "title": "惨死", "summary": bible.get("bad_end", "终究没能逃过。"),
                  "beat": "结局", "on_stage": [proto, threat], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    return specs, thr


def _linear_intro(bible, n, route, beat, nxt_route, proto, extra_on=None):
    """通用：序章/进入 线性场，最后一场跳到 nxt_route/01。返回 specs。"""
    intro = _fit(bible.get("intro", []), max(n, 1), lambda i: {"title": f"{route}{i+1}", "summary": ""})
    out = []
    cn = len(intro)
    for i, sc in enumerate(intro):
        out.append({"id": f"{route}/{i+1:02d}", "route": route, "title": sc.get("title") or f"{route}{i+1}",
                    "summary": sc.get("summary", ""), "beat": beat, "heroine": None, "is_end": False,
                    "on_stage": sc.get("on_stage") or ([proto] + (extra_on or [])), "fx": [],
                    "tail": [f"-> goto {route}/{i+2:02d}"] if i < cn - 1 else [f"-> goto {nxt_route}/01"]})
    return out


def _build_choices(bible, args):
    """群像道德抉择：序章→数次真两难抉择(信任增减)→终局→光明/灰色/黑暗。"""
    proto = bible.get("protagonist", {}).get("name", "我")
    cast = [c.get("name") for c in bible.get("characters", []) if c.get("name")][:4]
    cr = _fit(bible.get("crossroads", []), max(args.per_route, 2), lambda i: {"title": f"抉择{i+1}", "summary": ""})
    specs = _linear_intro(bible, args.common, "序章", "案发" if False else "进入", "抉择", proto, cast[:2])
    n = len(cr); good = 25
    HI = round(good * n * 0.66); MID = round(good * n * 0.33)
    thr = {"信任": HI}
    for i, sc in enumerate(cr):
        last = (i == n - 1)
        nxt = "终局/01" if last else f"抉择/{i+2:02d}"
        g = (sc.get("good") or "守住良知").strip(); h = (sc.get("hard") or "选择现实").strip()
        pm = (sc.get("summary") or sc.get("title") or "你必须做出抉择").strip()
        specs.append({"id": f"抉择/{i+1:02d}", "route": "抉择", "title": sc.get("title") or f"抉择{i+1}",
                      "summary": sc.get("summary", ""), "beat": "抉择", "on_stage": sc.get("on_stage") or [proto] + cast[:1],
                      "fx": [], "heroine": None, "is_end": False,
                      "tail": ["* " + pm, f"  - {g} -> 信任.总 +{good} -> goto {nxt}", f"  - {h} -> 信任.总 +0 -> goto {nxt}"]})
    specs.append({"id": "终局/01", "route": "终局", "title": "终局抉择", "summary": "所有选择在此刻结算",
                  "beat": "终局", "on_stage": [proto] + cast, "fx": [], "heroine": None, "is_end": False,
                  "tail": [f"? 信任.总 >= {HI} -> goto 结局/光明", f"? 信任.总 >= {MID} -> goto 结局/灰色", "-> goto 结局/黑暗"]})
    for k, t, summ in [("光明", "光明结局", bible.get("light_end", "")), ("灰色", "灰色结局", bible.get("gray_end", "")),
                       ("黑暗", "黑暗结局", bible.get("dark_end", ""))]:
        specs.append({"id": f"结局/{k}", "route": ENDING_ROUTE, "title": t, "summary": summ, "beat": "结局",
                      "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    return specs, thr


def _build_raising(bible, args):
    """养成育成：序章→数回合(分配属性)→考核→按最高属性分多结局 + 平凡结局。"""
    proto = bible.get("protagonist", {}).get("name", "我")
    mentor = bible.get("mentor", {}).get("name", "")
    stats = [s for s in bible.get("stats", []) if s.get("name")][:3] or \
            [{"name": "学识", "ending": "学者结局"}, {"name": "体魄", "ending": "勇者结局"}, {"name": "魅力", "ending": "名流结局"}]
    snames = [s["name"] for s in stats]
    rounds = _fit(bible.get("rounds", []), max(args.per_route, 2), lambda i: {"title": f"第{i+1}阶段", "summary": ""})
    on = [proto] + ([mentor] if mentor else [])
    specs = _linear_intro(bible, args.common, "序章", "进入", "回合", proto, [mentor] if mentor else [])
    n = len(rounds); gain = 20
    K = max(gain, round(gain * n * 0.55)); thr = {"属性": K}
    for i, sc in enumerate(rounds):
        last = (i == n - 1)
        nxt = "考核/01" if last else f"回合/{i+2:02d}"
        opts = ["* " + (sc.get("summary") or "这一阶段，把精力投向？")]
        for s in snames:
            opts.append(f"  - 钻研「{s}」 -> 属性.{s} +{gain} -> goto {nxt}")
        specs.append({"id": f"回合/{i+1:02d}", "route": "回合", "title": sc.get("title") or f"第{i+1}阶段",
                      "summary": sc.get("summary", ""), "beat": "回合", "on_stage": sc.get("on_stage") or on,
                      "fx": [], "heroine": None, "is_end": False, "tail": opts})
    cond = [f"? 属性.{s} >= {K} -> goto 结局/{s}" for s in snames]
    cond.append("-> goto 结局/平凡")
    specs.append({"id": "考核/01", "route": "考核", "title": "最终考核", "summary": "多年培养，今日见真章",
                  "beat": "考核", "on_stage": on, "fx": [], "heroine": None, "is_end": False, "tail": cond})
    for s in stats:
        specs.append({"id": f"结局/{s['name']}", "route": ENDING_ROUTE, "title": s.get("ending") or (s["name"] + "结局"),
                      "summary": s.get("ending", ""), "beat": "结局", "on_stage": on, "fx": [], "heroine": None,
                      "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/平凡", "route": ENDING_ROUTE, "title": "平凡结局", "summary": bible.get("common_end", "样样平平，归于寻常。"),
                  "beat": "结局", "on_stage": on, "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    return specs, thr


def _build_puzzle(bible, args):
    """解谜冒险：进入→数个谜题房(找道具+推进度)→最终谜题→通关/真相/困住。"""
    proto = bible.get("protagonist", {}).get("name", "我")
    pz = _fit(bible.get("puzzles", []), max(args.per_route, 2), lambda i: {"title": f"谜题{i+1}", "summary": ""})
    specs = _linear_intro(bible, args.common, "序章", "进入", "谜题", proto)
    n = len(pz); item_idx = max(0, min(n // 2, n - 2))
    linear = n - 1
    K = max(1, round(linear * 0.7)); thr = {"进度": K}
    for i, sc in enumerate(pz):
        last = (i == n - 1)
        nxt = "终局/01" if last else f"谜题/{i+2:02d}"
        spec = {"id": f"谜题/{i+1:02d}", "route": "谜题", "title": sc.get("title") or f"谜题{i+1}",
                "summary": sc.get("summary", ""), "beat": "谜题", "on_stage": sc.get("on_stage") or [proto],
                "fx": [], "heroine": None, "is_end": False, "tail": []}
        if i == item_idx:
            spec["tail"] = ["* 这个房间里似乎另有玄机：",
                            f"  - 仔细搜寻（耗时，但可能得关键道具） -> flag.关键道具 = true -> 进度.总 +1 -> goto {nxt}",
                            f"  - 速解机关、尽快离开 -> 进度.总 +0 -> goto {nxt}"]
        else:
            spec["fx"] = ["进度.总 +1"]
            spec["tail"] = [f"-> goto {nxt}"]
        specs.append(spec)
    specs.append({"id": "终局/01", "route": "终局", "title": "最终谜题", "summary": bible.get("goal", "面对最后一道关卡"),
                  "beat": "最终", "on_stage": [proto], "fx": [], "heroine": None, "is_end": False,
                  "tail": ["* 出口就在眼前：", "  - 用关键道具开启 -> goto 终局/判定开", "  - 强行破解机关 -> goto 终局/判定破"]})
    specs.append({"id": "终局/判定开", "route": "终局", "title": "开·判定", "summary": "", "beat": "判定",
                  "on_stage": [proto], "fx": [], "heroine": None, "is_end": False,
                  "tail": ["? flag.关键道具 == true -> goto 结局/通关", "-> goto 结局/困住"]})
    specs.append({"id": "终局/判定破", "route": "终局", "title": "破·判定", "summary": "", "beat": "判定",
                  "on_stage": [proto], "fx": [], "heroine": None, "is_end": False,
                  "tail": [f"? 进度.总 >= {K} -> goto 结局/真相", "-> goto 结局/困住"]})
    specs.append({"id": "结局/通关", "route": ENDING_ROUTE, "title": "通关/逃出", "summary": bible.get("win_end", "解开一切，走出生天。"),
                  "beat": "结局", "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/真相", "route": ENDING_ROUTE, "title": "真相", "summary": bible.get("truth", "破解谜题，窥见此地真相。"),
                  "beat": "结局", "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    specs.append({"id": "结局/困住", "route": ENDING_ROUTE, "title": "困住", "summary": bible.get("trap_end", "终究没能解开，困于此地。"),
                  "beat": "结局", "on_stage": [proto], "fx": [], "heroine": None, "is_end": True, "tail": ["@end"]})
    return specs, thr


def _galgame_sheet(bible, args, heroines):
    """取得 galgame beat-sheet：优先用编辑器存的 _meta.beats，否则按长度档生成富节拍。"""
    length = bible.get("_meta", {}).get("length") or getattr(args, "length_vn", "") or "中篇"
    mb = bible.get("_meta", {}).get("beats")
    if mb and mb.get("common") and mb.get("routes"):
        return mb["common"], mb["routes"], length
    common_b, route_b = _galgame_beatsheet(heroines, length)
    return common_b, {h: [dict(x) for x in route_b] for h in heroines}, length


def _build_galgame(bible, args):
    """富节拍 + 长度档：共通线先与各女主邂逅/升温(治入线突兀)，个别线序→契机→升温×k→…→急(治太短)。"""
    heroines = _hero_names(bible, args)
    hmap = {h.get("name"): h for h in bible.get("heroines", [])}
    common_b, routes_b, length = _galgame_sheet(bible, args, heroines)
    common_summ = bible.get("common", []) or []
    routes_summ = bible.get("routes", {})
    branch_prompt = bible.get("branch_prompt", "你决定去找谁？")
    proto = bible.get("protagonist", {}).get("name", "主角")
    base, good, poor, branch_bonus = 8, 20, 0, 5
    pre1, pre2 = 3, 5   # 共通线 邂逅/升温pre 给的小好感
    specs, thresholds = [], {}

    # —— 共通线（含分歧前的逐女主邂逅+升温，铺垫好再分流）——
    cn = len(common_b)
    common_bonus = {h: 0 for h in heroines}
    for i, b in enumerate(common_b):
        beat = b.get("type", "日常"); hero = b.get("hero")
        sid = f"{COMMON_ROUTE}/{i+1:02d}"
        summ = common_summ[i].get("summary", "") if i < len(common_summ) else ""
        on = (common_summ[i].get("on_stage") if i < len(common_summ) and common_summ[i].get("on_stage")
              else ([proto, hero] if hero else [proto] + heroines[:3]))
        spec = {"id": sid, "route": COMMON_ROUTE, "title": (common_summ[i].get("title") if i < len(common_summ) else "") or beat,
                "summary": summ, "beat": beat, "on_stage": on, "fx": [], "tail": [], "is_end": False,
                "heroine": (hero if hero and beat in ("邂逅", "升温") else None)}
        if hero and beat in ("邂逅", "升温"):
            inc = pre2 if beat == "升温" else pre1
            spec["fx"] = [f"好感.{hero} +{inc}"]; common_bonus[hero] = common_bonus.get(hero, 0) + inc
        if i == cn - 1:   # 分歧
            spec["beat"] = "分歧"
            opts = ["* " + branch_prompt]
            for h in heroines:
                txt = (hmap.get(h, {}).get("branch") or f"去找{h}").strip()
                opts.append(f"  - {txt} -> 好感.{h} +{branch_bonus} -> goto {h}线/01")
            spec["tail"] = opts
        else:
            spec["tail"] = [f"-> goto {COMMON_ROUTE}/{i+2:02d}"]
        specs.append(spec)

    # —— 各女主线（length 决定升温/日常数量）——
    want3 = (getattr(args, "endings", "3") == "3")
    for h in heroines:
        rb = routes_b.get(h) or _galgame_beatsheet([h], length)[1]
        n = len(rb)
        rsumm = routes_summ.get(h, []) or []
        choice_idx = set()
        for ci, b in enumerate(rb):
            if ci < n - 1 and b.get("type") == "転":
                choice_idx.add(ci)
        if want3:
            for ci, b in enumerate(rb):
                if ci < n - 1 and b.get("type") == "误会":
                    choice_idx.add(ci); break
        if not choice_idx:
            choice_idx.add(max(0, n - 2))
        nchoice = len(choice_idx)
        tier3 = want3 and nchoice >= 2
        linear_count = sum(1 for k in range(n - 1) if k not in choice_idx)
        min_aff = common_bonus.get(h, 0) + branch_bonus + linear_count * base
        good_thr = min_aff + 10
        true_thr = min_aff + (nchoice - 1) * good + 10
        thresholds[h] = true_thr
        ch = hmap.get(h, {}).get("choice", {}) or {}
        for i, b in enumerate(rb):
            beat = b.get("type", "升温")
            sid = f"{h}线/{i+1:02d}"
            summ = rsumm[i].get("summary", "") if i < len(rsumm) else ""
            title = (rsumm[i].get("title") if i < len(rsumm) else "") or beat
            on = (rsumm[i].get("on_stage") if i < len(rsumm) and rsumm[i].get("on_stage") else [proto, h])
            spec = {"id": sid, "route": f"{h}线", "title": title, "summary": summ, "beat": beat,
                    "on_stage": on, "fx": [], "tail": [], "is_end": False, "heroine": h}
            last = (i == n - 1)
            if last:
                spec["beat"] = "急"
                tail = [f"? 好感.{h} >= {true_thr} -> goto {ENDING_ROUTE}/true{h}"]
                if tier3:
                    tail.append(f"? 好感.{h} >= {good_thr} -> goto {ENDING_ROUTE}/good{h}")
                tail.append(f"-> goto {ENDING_ROUTE}/bad")
                spec["tail"] = tail
            elif i in choice_idx:
                gd = (ch.get("good") or "认真回应她").strip()
                pr = (ch.get("poor") or "敷衍带过").strip()
                pm_ = (ch.get("prompt") or f"{h}在等你的回应").strip()
                if i != max(choice_idx):
                    pm_ = f"面对{h}此刻的反应，你"
                nxt = f"{h}线/{i+2:02d}"
                spec["tail"] = ["* " + pm_,
                                f"  - {gd} -> 好感.{h} +{good} -> goto {nxt}",
                                f"  - {pr} -> 好感.{h} +{poor} -> goto {nxt}"]
            else:
                spec["fx"] = [f"好感.{h} +{base}"]
                spec["tail"] = [f"-> goto {h}线/{i+2:02d}"]
            specs.append(spec)

    # 结局
    for h in heroines:
        hh = hmap.get(h, {})
        rb = routes_b.get(h) or []
        nchoice = sum(1 for ci, b in enumerate(rb) if ci < len(rb) - 1 and b.get("type") in ("転", "误会"))
        h_tier3 = want3 and nchoice >= 2
        specs.append({"id": f"{ENDING_ROUTE}/true{h}", "route": ENDING_ROUTE,
                      "title": f"True End·{h}", "summary": hh.get("true_end", ""), "beat": "结局",
                      "on_stage": [proto, h], "fx": [], "tail": ["@end"], "is_end": True, "heroine": h})
        if h_tier3:
            specs.append({"id": f"{ENDING_ROUTE}/good{h}", "route": ENDING_ROUTE,
                          "title": f"Good End·{h}", "summary": hh.get("good_end", "") or "圆满但留一丝遗憾的结局",
                          "beat": "结局", "on_stage": [proto, h], "fx": [], "tail": ["@end"], "is_end": True, "heroine": h})
    bad = next((hmap.get(h, {}).get("bad_share") for h in heroines if hmap.get(h, {}).get("bad_share")), "谁都没能走到一起，独自一人。")
    specs.append({"id": f"{ENDING_ROUTE}/bad", "route": ENDING_ROUTE, "title": "Bad End",
                  "summary": bad, "beat": "结局", "on_stage": [proto],
                  "fx": [], "tail": ["@end"], "is_end": True, "heroine": None})
    return specs, thresholds


def _build_linear(bible, args):
    """线性主线：一条主线串到底，沿途选择点(影响好感·可引小分支再合并)，末尾按好感/真相分多结局。"""
    proto = bible.get("protagonist", {}).get("name", "主角")
    heroines = [h.get("name") for h in bible.get("heroines", []) if h.get("name")]
    main = bible.get("main", []) or []
    branches = bible.get("branches", {}) or {}
    endings = bible.get("endings", []) or []
    MR = "主线"
    n = len(main)
    if not endings:   # 兜底：没结局就按女主好感各给一个 + bad
        endings = [{"id": "true" + h, "cond": f"好感.{h} >= 60", "summary": h + "线圆满"} for h in heroines]
        endings.append({"id": "bad", "cond": "", "summary": "错过，各自走散。"})
    bad_id = next((e["id"] for e in endings if not e.get("cond")), endings[-1]["id"])
    # 分支合并点：branch名 → 引出场的下一主线场
    merge_to = {}
    for i, m in enumerate(main):
        for o in (m.get("choice") or {}).get("options", []) or []:
            b = o.get("branch")
            if b and b in branches:
                merge_to[b] = f"{MR}/{i+2:02d}" if i + 1 < n else f"{ENDING_ROUTE}/{endings[0]['id']}"
    specs = []
    for i, m in enumerate(main):
        sid = f"{MR}/{i+1:02d}"
        beat = "序" if i == 0 else ("急" if i == n - 1 else ("転" if (m.get("title") or "") in ("真相", "転") else "升温"))
        # 主角与本场某女主独处→标 heroine(注入信物/痛感/阶段)；多人/无女主→None
        hs_on = [h for h in heroines if h in (m.get("on_stage") or [])]
        spec = {"id": sid, "route": MR, "title": m.get("title") or f"第{i+1}场", "summary": m.get("summary", ""),
                "beat": beat, "on_stage": m.get("on_stage") or ([proto] + heroines[:2]), "fx": [], "tail": [],
                "is_end": False, "heroine": (hs_on[0] if len(hs_on) == 1 else None)}
        nxt = f"{MR}/{i+2:02d}" if i + 1 < n else None
        ch = m.get("choice") or {}
        if i == n - 1:   # 末场=结局门
            tail = [f"? {e['cond']} -> goto {ENDING_ROUTE}/{e['id']}" for e in endings if e.get("cond")]
            tail.append(f"-> goto {ENDING_ROUTE}/{bad_id}")
            spec["tail"] = tail
        elif ch.get("options"):   # 选择点
            opts = ["* " + (ch.get("prompt") or "你会怎么做？")]
            for o in ch["options"]:
                b = o.get("branch")
                tgt = f"{b}/01" if (b and b in branches) else nxt
                fx = (" -> " + o["fx"]) if o.get("fx") else ""
                opts.append(f"  - {o.get('text','选择')}{fx} -> goto {tgt}")
            spec["tail"] = opts
        else:
            spec["tail"] = [f"-> goto {nxt}"]
        specs.append(spec)
    # 小分支(末尾合并回主线)
    for b, scs in branches.items():
        m_to = merge_to.get(b) or (f"{MR}/02" if n > 1 else f"{ENDING_ROUTE}/{bad_id}")
        bn = len(scs)
        for j, sc in enumerate(scs):
            hs_on = [h for h in heroines if h in (sc.get("on_stage") or [])]
            specs.append({"id": f"{b}/{j+1:02d}", "route": b, "title": sc.get("title") or f"{b}{j+1}",
                          "summary": sc.get("summary", ""), "beat": "过渡", "on_stage": sc.get("on_stage") or [proto],
                          "fx": [], "tail": [f"-> goto {b}/{j+2:02d}"] if j < bn - 1 else [f"-> goto {m_to}"],
                          "is_end": False, "heroine": (hs_on[0] if len(hs_on) == 1 else None)})
    # 结局
    for e in endings:
        own = next((h for h in heroines if h and h in e.get("id", "")), None)
        specs.append({"id": f"{ENDING_ROUTE}/{e['id']}", "route": ENDING_ROUTE, "title": e.get("id"),
                      "summary": e.get("summary", ""), "beat": "结局", "on_stage": [proto] + ([own] if own else []),
                      "fx": [], "tail": ["@end"], "is_end": True, "heroine": own})
    return specs, {}


# 登场/相遇机位池（治"每个女主每场都风铃+推门+站门口+回头杀"）——按场序确定性轮换
ENTRY_POOL = [
    "对方已经在场景里（别再写她推门进来），从一个正在做的小动作切入",
    "先用一通电话/一条消息，隔空起戏，见面前已有信息差",
    "在店外/街上/路口偶遇，不在店内",
    "我后到——她比我先到了，已等了一会儿",
    "隔着橱窗/门缝/帘子先看到对方，再照面",
    "两人本就同处一室，戏从一句对话中途自然展开",
    "在一个非日常的地点见面（她家/医院/排练室/天台/车上）",
    "她正背对着我忙别的，没立刻注意到我",
]


def _scene_seq(sid, route=""):
    m = re.search(r"(\d+)\s*$", sid or "")
    return (int(m.group(1)) if m else 0) + sum(ord(c) for c in (route or ""))


DIAL_HINT = {
    "更甜": "情感更甜更暧昧，多一点心动、脸红与糖分",
    "更虐": "情感更克制压抑、更虐心，加重遗憾、误会或代价",
    "更短": "更精炼，砍掉冗余，只留最戳人的句子与动作",
    "更长": "更舒展，多一层细节/心理/留白，但不注水",
    "换视角": "换一个切入角度或场景调度重写一遍，剧情功能不变但写法新",
    "更含蓄": "更克制内敛，多用潜台词与留白，别把情绪说破",
    "更直接": "情感更外露、节奏更快一些",
    "更日常": "降一档强度，写成更生活化的相处",
    "更高能": "升一档强度，冲突/情感更激烈",
}


def _cast_map(bible):
    """合并全类型角色→(身份, 声口, 内核/动机)，供写作注入声口。"""
    c = {}
    for h in bible.get("heroines", []):
        if h.get("name"):
            c[h["name"]] = ("女主·" + h.get("archetype", ""), h.get("voice", ""), h.get("core", ""))
    for sp in bible.get("supporting", []):   # 用户在企划里加的配角/次要角色
        if sp.get("name"):
            c[sp["name"]] = ("配角·" + sp.get("role", ""), sp.get("voice", ""), sp.get("desc", ""))
    for s in bible.get("suspects", []):
        if s.get("name"):
            c[s["name"]] = ("嫌疑人" + ("·真凶" if s.get("is_culprit") else ""), s.get("voice", ""),
                            "动机:" + s.get("motive", "") + "｜说辞:" + s.get("alibi", ""))
    for cp in bible.get("companions", []):
        if cp.get("name"):
            c[cp["name"]] = ("同伴", cp.get("voice", ""), cp.get("fate", ""))
    for ch in bible.get("characters", []):   # 多线抉择群像
        if ch.get("name"):
            c[ch["name"]] = ("群像·" + ch.get("stance", ""), ch.get("voice", ""), "牵涉:" + ch.get("stake", ""))
    mt = bible.get("mentor", {})
    if mt.get("name"):
        c[mt["name"]] = ("导师/培养者", mt.get("voice", ""), "")
    th = bible.get("threat", {})
    if th.get("name"):
        c[th["name"]] = ("威胁/怪物", "", th.get("nature", "") + "｜规律:" + th.get("rule", ""))
    return c


GAL_LIKE = ("galgame恋爱", "乙女恋爱", "纯爱催泪", "科学ADV", "穿越爽文", "线性主线")   # 共用女主/关键人物+信物+痛感+信息边界+关系阶段一套逻辑

# 关系阶段模型（用好感进程衡量，每阶段的称呼/基调/边界/潜台词不同；再叠加性格调制）。
# 元组：(阶段名, 称呼倾向, 基调与可做, 边界·还不要, 潜台词)
STAGE_COMMON = {
    "开场": ("尚未相识", "—", "立世界与主角，女主未登场或仅惊鸿一瞥", "", ""),
    "邂逅": ("初识·陌生", "用姓氏/职务/泛称，不直呼名", "礼貌、试探、保持距离；好奇但有分寸", "不能交心、不知对方私事、不暧昧", "彼此打量，留一点没说破的好奇"),
    "升温": ("渐熟·有好感苗头", "开始用名字或自然称呼", "轻松些、偶尔玩笑、愿意多停留", "还不到表白/越界，心动是隐约的", "话里多了在意，却都装作随意"),
    "日常": ("相处累积", "随当前关系", "自然相处、点到为止", "", "在日常里悄悄靠近"),
    "分歧": ("被迫抉择", "随当前", "情绪推高、要做选择", "", "选择背后是已生的在意"),
}
STAGE_ROUTE = {
    "序": ("独处·渐熟", "名字/略亲近", "第一次真正独处，定调、试探彼此", "还不浓烈，留白", "靠近的好奇与一点紧张"),
    "契机": ("有了交集·靠近", "名字", "因一件事走近、开始在意对方反应", "未挑明", "在意写在细节里"),
    "升温": ("心动期", "亲近称呼/昵称苗头", "明显在乎、肢体距离近、欲言又止、会脸红或回避", "尚未挑明关系，靠潜台词", "心动藏不住又不肯说破"),
    "误会": ("紧绷·回落", "可能退回客气", "克制、受伤、别扭，话带刺或冷淡", "别轻易和好", "口是心非——其实在乎才会气"),
    "和解": ("更进一层", "更亲近", "袒露真心、比之前更近", "", "和解后更黏、更敢示弱"),
    "転": ("交心·真相后", "亲密", "揭真相后关系质变，坦诚或剧烈波动", "", "看见真实的彼此"),
    "危机": ("至暗·更深", "亲密但痛", "至暗时刻、依赖与守护、痛", "", "越痛越显羁绊之深"),
    "急": ("告白·恋人前夜", "最亲密/直呼其名", "情感爆发、告白/守护/抉择，敢说情话与重话", "", "把所有没说的说出来"),
    "结局": ("尘埃落定", "恋人/最亲密", "余韵、确认关系或遗憾", "", "走过全程后的笃定或怅惘"),
}


def stage_of(route, beat, common_route):
    return (STAGE_COMMON if route == common_route else STAGE_ROUTE).get(beat)


def _relnet_block(bible, spec):
    """注入本场在场角色【两两之间】的关系(不止主角↔女主) + '没见过面就别熟络'铁律。"""
    on = set(spec.get("on_stage", []))
    proto = bible.get("protagonist", {}).get("name", "")
    notes = []
    for r in bible.get("relations", []) or []:
        w = r.get("who", [])
        if len(w) >= 2 and w[0] in on and w[1] in on:
            notes.append(f"{w[0]}↔{w[1]}：{r.get('type','')}（{r.get('note','')}"
                         + (f"；初始：{r.get('status','')}" if r.get('status') else "") + "）")
    others = [n for n in on if n != proto]
    block = ""
    if notes:
        block += "\n【在场角色之间的关系(据此演他们彼此的互动，不止他们与主角的关系)】" + "；".join(notes)
    if len(others) >= 2:
        block += ("\n【关系铁律·防穿帮】任意两个角色若在本场之前剧情里**没正式见过面**，必须按『初次见面』处理(陌生、需要介绍、有距离感)——"
                  "**绝不能让两个配角一照面就熟络/直呼其名/知道对方私事**；"
                  "**关系为『陌生/点头之交』的两人若本场首次正式交谈，要写出『从生疏到破冰』的过程(起初有距离、客气或试探，再慢慢松动)，别一上来就熟络打趣、别跳过破冰当老熟人**；"
                  "已认识的则按其既定关系与当前阶段自然互动，关系随剧情推进自然演变(别凭空跳变)。")
    return block


def gen_body(spec, bible, prev_sum, next_sum, wcli, gtext, settext="", sname="", dial="", prior="", outline=None):
    wc, wm, _ = wcli
    gt = bible.get("_meta", {}).get("gametype", "galgame恋爱")
    hmap = {h.get("name"): h for h in bible.get("heroines", [])}
    cast = _cast_map(bible)
    proto = bible.get("protagonist", {})
    voices = []
    for nm in spec["on_stage"]:
        if nm == proto.get("name"):
            voices.append(f"  · {nm}（主角·第一人称我）：{proto.get('voice','')}")
        elif nm in cast:
            r, v, core = cast[nm]
            voices.append(f"  · {nm}（{r}）：声口 {v}｜{core}")
    role, value, intensity = beat_brief(spec["beat"])
    theme = bible.get("theme", "")
    # 类型相关写作要点
    if gt == "侦探推理":
        type_note = ("【侦探剧本要点】客观冷峻、重观察与推理；本场要么**埋一条线索**(给具体物证/口供/现场细节)、"
                     "要么让嫌疑人言行露出**可疑点或破绽**(真凶要藏、无辜者也各有隐情)；旁白多记录'我'看到/推断到什么。")
        secret_block = f"\n【本案真相(你心里有数、别提前抖给玩家)】{bible.get('truth','')}"
    elif gt == "恐怖生存":
        type_note = ("【恐怖剧本要点】第一人称、渐强恐惧；多用**感官细节**(声音/气味/温度/余光)与**克制留白**，少血浆；"
                     "威胁出场要遵守它的规律(rule)，给玩家可感知的危险线索；让'我'的理智与判断受环境侵蚀。")
        secret_block = f"\n【恐怖背后的真相(暗示为主)】{bible.get('truth','')}"
    elif gt == "多线抉择":
        type_note = ("【群像抉择要点】把**核心两难**演足：让相关角色各自有理、有代价；抉择场要把利害摆到玩家面前，"
                     "不替玩家下结论。重在道德重量与群像反应，避免说教。")
        secret_block = f"\n【贯穿困境(隐于戏中)】{bible.get('dilemma','')}"
    elif gt == "养成模拟":
        type_note = ("【养成要点】写出被培养者在该阶段的成长、心声与师徒/陪伴关系；让'投入哪个方向'的取舍有体感"
                     "(时间/天赋/期望的拉扯)，别只是数值。")
        secret_block = ""
    elif gt == "文字解谜":
        type_note = ("【解谜要点】客观描述**场景、机关、线索**，让玩家能据此推解(公平)；'我'多观察与试探；"
                     "气氛(密室/古墓)要到位，但解法要有迹可循；关键道具的取舍要有代价感。")
        secret_block = f"\n【此地真相(暗示为主)】{bible.get('truth','')}"
    else:
        if gt == "科学ADV":
            type_note = ("【科学ADV要点】理性悬疑+时间循环(命运石之门式)：冷静的第一人称推进，重因果链与伏笔；"
                         "本场让'我'对真相/世界线的认知、或与关键人物的羁绊发生一次可感变化；该埋的时间线索埋下、该回收的因果在此扣合；烧脑但自洽，氛围有科幻悬疑的紧绷。")
        elif gt == "乙女恋爱":
            type_note = ("【乙女向要点】第一人称'我'是女性视角、少女心动笔触；男主各有魅力侧面与反差萌；"
                         "**本场让'我'与他的关系值发生一次可感变化**(心动/误会/释然/被守护)，用具体动作或越界台词落地。")
        elif gt == "纯爱催泪":
            type_note = ("【纯爱催泪要点】先用细腻温暖的日常把羁绊养厚，再让命运(疾病/离别/记忆)悄悄逼近；"
                         "**本场关系值要实打实动一格**；克制不煽情，靠细节与留白蓄力，为后面的催泪一刀铺路。")
        elif gt == "穿越爽文":
            type_note = ("【穿越爽文要点】节奏快、爽点密集：本场要落一个**爽点**(扮猪吃虎/打脸/绝境翻盘/扬眉吐气)，且先抑后扬、铺垫到位才放；"
                         "金手指/实力的运用要有规则与成长感，别无脑无敌；对手立得住、被打脸才解气；红颜/伙伴的互动有动机不工具化。")
        else:
            type_note = ("【galgame要点】对白驱动、第一人称代入；各女主声口差异化；**本场让'我'与她的关系值发生一次可感变化**"
                         "(更近/更远/误会/释然/心动/受伤)，用具体动作或越界台词落地；只交代信息而关系不变=废场。")
        hero = hmap.get(spec.get("heroine"), {}) if spec.get("heroine") else {}
        secret_block = ""
        if hero:
            _truth = hero.get("turn") or hero.get("secret", "")
            if spec["beat"] == "転":
                secret_block = f"\n【本场要揭开的真相/反转(転的核心，要有冲击，并重新解释之前的细节)】{_truth}"
            elif spec["beat"] in ("危机", "急", "结局"):
                secret_block = f"\n【已揭真相(承接)】{_truth}"
            elif _truth:   # 所有铺垫场都告知最终真相，防止"埋的细节"与日后真相打架(治真相两套口径)
                secret_block = (f"\n【这条线日后要揭的真相(本场只暗示、埋伏笔，别说破)】{_truth}"
                                f"\n**本场若埋与该真相相关的细节(如某条消息/某件物/某件事的来龙去脉)，必须和上面这个最终真相完全一致——别即兴编一个日后会自相矛盾的版本。**"
                                + (f"\n【共通线已埋的钩子(可呼应)】{hero.get('setup','')}" if hero.get('setup') else ""))
        ks = (hero or {}).get("keepsake") if hero else None
        if ks:
            kstr = ("；".join(x for x in [ks.get("item", ""), ks.get("detail", ""),
                    ("来历:" + ks.get("owner", "")) if ks.get("owner") else "",
                    ("损坏:" + ks.get("damage", "")) if ks.get("damage") else ""] if x)
                    if isinstance(ks, dict) else str(ks))
            if kstr:
                secret_block += (f"\n【{spec.get('heroine')}的核心信物·全线唯一(铁律)】{kstr}。"
                                 "凡涉及她的旧物/求修/睹物思人，**必须就是这一件**：形态/材质/刻字/归属家人/家人生死全程一致，"
                                 "不得换成别的物件、不得改来历或家人是否在世。")
        if hero and spec["beat"] in ("転", "危机", "急", "结局"):
            kn = hero.get("knife") or hero.get("wound") or ""
            if kn:
                secret_block += (f"\n【情感重击·这条线的刀】{kn}。本场要把前面铺过的温情/日常细节在此**重新解读成伏笔**，"
                                 "揭出失去/代价/无法挽回，敢写痛、给余味，别一笔滑过去——galgame/言情最戳人的正是这一刀。")
        if hero and spec["beat"] == "邂逅":
            secret_block += (f"\n【首次登场·必须写足出场过程(治'凭空出现')】本场是 {spec.get('heroine')} 在全剧的**第一次出现**："
                             "要交代她**怎么出现/进入这个场景**(从声音/动静/光影/门口…自然引出，给一个有记忆点的亮相)，"
                             "并用『我』的视角带出她的**外貌**(发型/衣着/神态/标志特征"
                             + (f"，对齐设定：{hero.get('appearance','')}" if hero.get('appearance') else "")
                             + ")，写出『我』对她的第一印象与第一次交流；"
                             "**绝不能让她凭空已经在场里、或省略登场直接对话**；登场方式也要和另一位女主的首次登场明显不同，别都用同一套机位。")
        if hero and spec.get("heroine"):   # 关系阶段 × 性格：让好感+人设真正驱动本场的称呼/基调/分寸
            st = stage_of(spec["route"], spec["beat"], COMMON_ROUTE)
            if st:
                nm, call, tone, cannot, sub = st
                secret_block += (f"\n【当前关系阶段·{nm}】基调：{tone}；称呼倾向：{call}"
                                 + ("；边界(还不要)：" + cannot if cannot else "")
                                 + ("；潜台词：" + sub if sub else "") + "。"
                                 f"\n**按好感进程走、并用她的性格调制此阶段的反应**——她是「{hero.get('archetype','')}」、内核「{hero.get('core','')}」"
                                 f"{('、痛点「'+hero.get('wound','')+'」') if hero.get('wound') else ''}：傲娇则口是心非、温柔则直接体贴、高冷则克制隐忍、元气则外放——"
                                 "**别让不同女主在同一阶段反应雷同，也别跳阶段(没到心动期就别暧昧、初识别交心)**。")
    sysp = ("你是顶尖互动剧本编剧（galgame/侦探/恐怖通吃，兼通影视场景法）。按给定背景语域与类型要点写**单场正文**。"
            "只写正文：开头必给一行 `@bg 地点/时段/天气`（三段，如 `@bg 旧宅书房/深夜/暴雨`），可选 `@bgm/@se`；"
            "**若本场与上一场的时间或地点不同，@bg 之后必须先用一两句旁白交代时空过渡(隔了多久、人从哪到了哪、因何而来)，再进入对白——绝不能不交代就直接在新场景开口，那是瞬移。**随后是对白与少量旁白。"
            "**严禁**输出 frontmatter、选择项(`*`/`-`)、goto/跳转、`? 条件`、`@end`、数值——这些由系统拼接。"
            "**任何一行都不要以 `*` 或 `-` 开头**（强调/动作也别用星号，用旁白或括号表达）。"
            "第一人称『我』(主角)视角；台词格式 `角色（表情）：台词`；各角色声口必须差异化、不串味。"
            "**【铁律·场景必须'转'】**每场都要让局势/关系/认知发生一次可感变化；只交代信息而无变化=废场，宁可删。"
            "克制旁白、靠台词与潜台词与细节演出，别用旁白直接报情绪；避免欧化长句、翻译腔与 AI 套话。"
            "**所有文字（含 @bg/@bgm/@se 的地点氛围名）一律用简体中文，绝不出现日文假名或日式汉字词。**")
    _lf = {"短篇": 1, "中篇": 1, "长篇": 2, "巨制": 3}.get(bible.get("_meta", {}).get("length", "中篇"), 1)
    _wb = {1: (360, 600, 200, 380), 2: (650, 1100, 450, 780), 3: (900, 1500, 650, 1050)}[_lf]  # 重场下,重场上,常规下,常规上
    setblock = f"【世界背景：{sname}】(语域/称谓/意象/禁词须严格贴合)\n{settext[:1100]}\n\n" if settext else ""
    setblock += type_note + "\n\n"
    intens_hint = {1: "强度低，轻笔过场", 2: "强度中低，铺垫", 3: "强度中，关系升温/小冲突",
                   4: "强度高，冲击/至暗，慢下来精写", 5: "强度爆表，情感高潮，全力写足"}.get(intensity, "")
    _stage = bible.get("stage", "") or bible.get("_meta", {}).get("setting", "")
    user = (setblock +
            (f"【世界观锚定·防漂移(重要)】主舞台：{_stage}；主角 {proto.get('name','')} 的身份始终是『{(proto.get('desc','') or '')[:46]}』。"
             "本场 @bg 地点要落在这个世界观内、贴合主角身份与处境；**绝不能把主角写成另一种职业/身份**(如把『食堂老板』写成写字楼上班族)、"
             "也**别把固定的主场景换成不相干的地方**(如把店换成某人家里)，除非剧情有明确、合理的转场理由。\n\n" if _stage else "") +
            (f"【类型语域要点】\n{gtext[:700]}\n\n" if gtext else "") +
            f"【本场】{spec['id']} 〔{spec['title']}〕\n【节拍职能】{spec['beat']}：{role}\n"
            f"【本场价值转向】{value}　【强度】{intensity}/5（{intens_hint}）" +
            (f"\n【全作核心走向(宏观·本场服从大局)】{bible.get('concept','')}" if bible.get('concept') else "")
            + (f"\n【设定词条·前置统一口径(涉及到这些事件/事物/角色/组织时，按既定设定写，别另编)】{bible.get('_refs','')}" if bible.get('_refs') else "")
            + (f"\n【全作主题(隐于戏中，别说教)】{theme}" if theme else "") + secret_block +
            f"\n【梗概】{spec['summary'] or '（按节拍职能合理展开）'}\n【在场及声口/内核】\n" + "\n".join(voices) +
            (f"\n【本线至此已发生(保持延续：人物状态/称呼/已成事实别矛盾或倒退；称呼随关系自然演变；**已发生过的关键事件——如已送修某物/已表白/已和解/已得知某真相——别重复发生一次、也别当没发生过**)】{prior}" if prior else "")
            + (("\n【本场叙事功能(层2大纲指定，本场必须完成这件叙事工作)】" + outline["function"]) if outline and outline.get("function") else "")
            + (("\n【在本场埋下伏笔(自然带过、只暗示别说破，给日后回收留下可辨认的线索)】" + "；".join(outline["plant"])) if outline and outline.get("plant") else "")
            + (("\n【在本场回收伏笔(呼应前文埋下的同一处细节，给读者『原来如此』的扣合，别生硬)】" + "；".join(outline["payoff"])) if outline and outline.get("payoff") else "")
            + (f"\n【登场调度(避免雷同)】本场角色相遇/登场方式采用：『{ENTRY_POOL[_scene_seq(spec['id'], spec['route']) % len(ENTRY_POOL)]}』。"
               "禁用『风铃/门铃响→推门进来→站在门口』这套老机位；禁止用『转身/走到门口又回头，留下半句话』收尾，换一种结束方式。"
               if spec["beat"] != "邂逅" and len([n for n in spec['on_stage'] if n != proto.get('name')]) else "")
            + ((f"\n【关系延续(铁律)】{spec['heroine']}与『我』早在共通线就已相识相熟，此处**绝非初次见面**："
                "禁止自我介绍、互通姓名、『你也…?』式陌生试探、『愣住才知道她身份』；从已建立的熟稔(朋友/暧昧)自然续写。")
               if gt in GAL_LIKE and spec.get("heroine") and spec["route"] != COMMON_ROUTE else "")
            + ("\n【这是通用 Bad End】只写主角『我』独自一人的怅惘与未竟——基调是错过、遗憾、各自走开；"
               "**不要让任何一位女主出场、也不要深情回忆到像在一起**，要有明确的失落/落空感。"
               if spec.get("is_end") and not spec.get("heroine") and gt in GAL_LIKE else "")
            + (("\n【信息边界(防穿帮·重要)】角色只能知道『本场之前剧情已交代过』的信息；初识/早期彼此还是陌生人，"
                "**绝不能一开口就知道对方的过去/职业内情/隐私/家事**（如初见就说『听说你退伍了』属于穿帮），这类信息须靠后续剧情逐步揭露；"
                "称呼也要符合当前关系阶段(陌生→客气→熟稔)。")
               if gt in GAL_LIKE and len([n for n in spec['on_stage'] if n != proto.get('name')]) else "")
            + ("\n【误会来源要合理】制造误会的那句话/那件事，必须来自**合乎逻辑、确实可能知情**的人或渠道；"
               "**别让不在场、不相识、不可能知道内情的角色凭空说出他根本接触不到的隐私**(例：让一个素不相识的人精准点评你的私人物件)——那是穿帮，不是冲突。"
               if spec.get("beat") == "误会" else "")
            + f"\n【上一场】{prev_sum or '（无）'}\n【下一场】{next_sum or '（无）'}\n\n"
            + (("【转场过渡(防瞬移·重要)】本场开头先用一两句交代与【上一场】之间的**时空过渡**——隔了多久(当晚/三天后/一周后…)、人从哪来到了哪、因何来到此地；要与本场 @bg 的地点/时段一致，自然承接。**别一开场就让角色突兀地出现在新地点对话**，那样读者会觉得是瞬移。\n") if prev_sum else "")
            + _relnet_block(bible, spec)
            + ((f"写约 {_wb[0]}-{_wb[1]} 字，慢下来精写这场重头戏，要有起伏；" if intensity >= 4
                else f"写约 {_wb[2]}-{_wb[3]} 字，对白为主、旁白点到；")
               + ("**务必写足篇幅**：多打几个回合的对白来回、补足神态/动作/环境/心理细节、把情绪铺开，别三两句就收——但不许注水重复、不许凑字。" if _lf >= 2 else ""))
            + "结尾自然收束到一个小钩子（疑点/心动/未尽之言），**不要**写选择/跳转/结局标记。"
            + (f"\n【本次重写调档】{DIAL_HINT.get(dial, dial)}" if dial else ""))
    body = nvlib.chat(wc, wm, sysp, user, temperature=0.85)
    if not body or body.startswith("__ERROR__"):
        return f"@bg {spec['title']}\n\n　　（此场待写：{spec['summary']}）"
    body = body.strip()
    if KANA.search(body):  # 混入日文假名 → 强制中文化重写一次
        fix = nvlib.chat(wc, wm, "你是中文母语校订。把下文里所有日文假名/日式词改写成自然简体中文，"
                         "保持剧情/格式/台词不变，只改语言。直接输出改后全文。", body, temperature=0.3)
        if fix and not fix.startswith("__ERROR__") and not KANA.search(fix):
            body = fix.strip()
    return _dekana_directives(body)


KANA = re.compile(r"[぀-ヿ]")
_DIR_FALLBACK = {"bg": "场景", "bgm": "轻音乐", "se": "音效"}


def _dekana_directives(body):
    """兜底：@bg/@bgm/@se 标记里若仍残留假名，去掉假名；清空则用中文通用名。"""
    out = []
    for ln in body.splitlines():
        m = RE_DIRECTIVE.match(ln.strip())
        if m and KANA.search(ln):
            key, arg = m.group(1), m.group(2)
            cleaned = KANA.sub("", arg).strip(" /·-—").strip()
            if not cleaned or KANA.search(cleaned):
                cleaned = _DIR_FALLBACK.get(key.lower(), "")
            out.append(f"@{key} {cleaned}".rstrip())
        else:
            out.append(ln)
    return "\n".join(out)


def scene_filename(spec):
    tok = spec["id"].split("/", 1)[1]
    safe = re.sub(r'[\\/:*?"<>|]', "", spec["title"])[:20] or tok
    return f"{tok}-{safe}.md"


def scene_fingerprint(spec):
    """场景'企划指纹'：随 标题/梗概/在场/节拍/接线 变化而变（不含正文）。用于只重生成受改动影响的场。"""
    import hashlib
    key = json.dumps({"t": spec.get("title"), "s": spec.get("summary"), "o": spec.get("on_stage"),
                      "b": spec.get("beat"), "fx": spec.get("fx"), "tail": spec.get("tail")},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:10]


def assemble_scene(spec, body):
    fp = scene_fingerprint(spec)
    fm = (f"---\n场景: {spec['id']}\n标题: {spec['title']}\n路线: {spec['route']}\n"
          f"出场人物: [{', '.join(spec['on_stage'])}]\n戏份: {'重场' if spec['beat'] in ('転','危机','急','分歧','案发','指认','遭遇','抉择','终局','考核','最终') else '常规'}\n"
          f"指纹: {fp}\n---\n")
    mid = "\n".join(spec["fx"])
    tail = "\n".join(spec["tail"])
    parts = [fm.strip(), body.strip()]
    if mid:
        parts.append(mid)
    if tail:
        parts.append(tail)
    return "\n\n".join(parts) + "\n"


def _backup_write(path, content):
    if os.path.exists(path):
        bdir = os.path.join(SCRIPT_DIR, ".backup")
        os.makedirs(bdir, exist_ok=True)
        import shutil
        rel = os.path.relpath(path, SCRIPT_DIR).replace(os.sep, "_")
        shutil.copy2(path, os.path.join(bdir, rel + ".bak"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write(content)


def write_aux(bible, base, heroines, thresholds, gname):
    def w(rel, content, force=False):
        p = os.path.join(base, rel)
        if os.path.exists(p) and not force:
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w", encoding="utf-8").write(content.strip() + "\n")
    meta = bible.get("_meta", {}) or {}
    gt = meta.get("gametype", "galgame恋爱")
    proto = bible.get("protagonist", {})
    cards = [f"# 设定/人物.md ——（nv vn gen·{gt}·Draft，请精修）\n",
             f"## {proto.get('name','主角')}（主角）\n- 处境：{proto.get('desc','')}\n- 声口：{proto.get('voice','')}\n"]
    if gt == "侦探推理":
        cards.append(f"\n> 被害/案情：{bible.get('victim','')}\n> 真相：{bible.get('truth','')}\n")
        for s in bible.get("suspects", []):
            cards.append(f"## {s.get('name','')}（嫌疑人{'·真凶' if s.get('is_culprit') else ''}）\n"
                         f"- 外貌：{s.get('appearance','')}\n- 声口：{s.get('voice','')}\n- 动机：{s.get('motive','')}\n"
                         f"- 不在场说辞：{s.get('alibi','')}\n- 指向TA的线索：{s.get('clue','')}\n- 红鲱鱼(无辜隐情)：{s.get('red_herring','')}\n")
    elif gt == "恐怖生存":
        th = bible.get("threat", {})
        cards.append(f"\n## {th.get('name','威胁')}（威胁）\n- 本质：{th.get('nature','')}\n- 行动规律/弱点：{th.get('rule','')}\n- 真相：{bible.get('truth','')}\n")
        for c in bible.get("companions", []):
            cards.append(f"## {c.get('name','')}（同伴）\n- 声口：{c.get('voice','')}\n- 下场：{c.get('fate','')}\n")
    elif gt == "多线抉择":
        cards.append(f"\n> 核心两难：{bible.get('dilemma','')}\n")
        for c in bible.get("characters", []):
            cards.append(f"## {c.get('name','')}（{c.get('stance','')}）\n- 声口：{c.get('voice','')}\n- 在抉择中的利害：{c.get('stake','')}\n")
    elif gt == "养成模拟":
        mt = bible.get("mentor", {})
        if mt.get("name"):
            cards.append(f"## {mt.get('name')}（培养者）\n- 声口：{mt.get('voice','')}\n")
        for s in bible.get("stats", []):
            cards.append(f"## 属性·{s.get('name','')}\n- 含义：{s.get('desc','')}\n- 专属结局：{s.get('ending','')}\n")
    elif gt == "文字解谜":
        cards.append(f"\n> 目标：{bible.get('goal','')}\n> 真相：{bible.get('truth','')}\n")
        for p in bible.get("puzzles", []):
            cards.append(f"## {p.get('title','')}\n- 情境：{p.get('summary','')}\n- 解法关键：{p.get('clue','')}\n")
    else:
        for h in bible.get("heroines", []):
            cards.append(f"## {h.get('name','')}（女主·{h.get('archetype','')}）\n"
                         f"- 外貌：{h.get('appearance','')}\n- 声口：{h.get('voice','')}\n"
                         f"- 公开人设/真实内核：{h.get('core','')}\n- 秘密(个别线揭)：{h.get('secret','')}\n"
                         f"- 共通线埋的钩子(setup)：{h.get('setup','')}\n- 她线【転】真相：{h.get('turn','')}\n"
                         f"- True End：{h.get('true_end','')}\n- 好感阈值：{thresholds.get(h.get('name'),'')}\n")
    w("设定/人物.md", "\n".join(cards))
    bt = meta.get("title", "")
    tline = f"《{bt}》" if bt else ""
    w("设定/世界观.md", f"# 设定/世界观.md{('　' + tline) if tline else ''}\n\n> nv vn gen·{gt}·Draft。\n\n"
      f"- 书名：{tline or '（未定）'}\n- 游戏类型：{gt}\n- 世界背景：{meta.get('setting', DEFAULT_SETTING)}\n"
      f"- 概念：{bible.get('concept','')}\n- 主题：{bible.get('theme','')}\n- 舞台：{bible.get('stage','')}\n")
    if gt == "侦探推理":
        K = thresholds.get("线索", "")
        w("追踪/线索账本.md", f"# 线索账本（{gt}）\n\n> 调查取证累计 线索.总；真相结局需 线索.总 ≥ {K} 且指认正确。\n\n"
          "| 线索 | 来源 | 指向 | 真/红鲱鱼 |\n|----|----|----|----|\n")
        w("追踪/结局表.md", f"# 结局表（{gt}）\n\n| 结局 | 条件 |\n|----|----|\n"
          f"| 结局/真相 | 指认真凶 且 线索.总 ≥ {K} |\n| 结局/误判 | 指认错误 或 线索不足却硬指认 |\n| 结局/悬案 | 主动结案存疑 |\n")
    elif gt == "恐怖生存":
        K = thresholds.get("理智", "")
        w("追踪/理智与物资.md", f"# 理智与物资（{gt}）\n\n> 探索增减 理智.值；搜寻得 flag.关键道具。\n\n"
          "| 变量 | 含义 | 何处变动 |\n|----|----|----|\n| 理智.值 | 主角神智 | 惊吓-/安全+ |\n| flag.关键道具 | 逃生关键 | 冒险搜刮获得 |\n")
        w("追踪/结局表.md", f"# 结局表（{gt}）\n\n| 结局 | 条件 |\n|----|----|\n"
          f"| 结局/生还 | 用关键道具逃出(有 flag.关键道具) |\n| 结局/真相 | 躲藏且 理智.值 ≥ {K} |\n| 结局/惨死 | 其余 |\n")
    elif gt == "多线抉择":
        HI = thresholds.get("信任", "")
        w("追踪/抉择账本.md", f"# 抉择账本（{gt}）\n\n> 良知/正道选项累加 信任.总；终局按信任分流。\n\n"
          "| 抉择 | 良知选项 | 现实选项 | 代价 |\n|----|----|----|----|\n")
        w("追踪/结局表.md", f"# 结局表（{gt}）\n\n| 结局 | 条件 |\n|----|----|\n"
          f"| 结局/光明 | 信任.总 ≥ {HI} |\n| 结局/灰色 | 居中 |\n| 结局/黑暗 | 信任偏低 |\n")
    elif gt == "养成模拟":
        K = thresholds.get("属性", "")
        sn = "、".join(s.get("name", "") for s in bible.get("stats", []))
        w("追踪/属性账本.md", f"# 属性账本（{gt}）\n\n> 各回合投入培养 属性.<名>；考核按最高属性分流(阈值 {K})。\n\n"
          f"- 属性：{sn}\n")
        w("追踪/结局表.md", f"# 结局表（{gt}）\n\n| 结局 | 条件 |\n|----|----|\n"
          + "".join(f"| 结局/{s.get('name','')} | 属性.{s.get('name','')} ≥ {K} |\n" for s in bible.get("stats", []))
          + "| 结局/平凡 | 无属性达标 |\n")
    elif gt == "文字解谜":
        K = thresholds.get("进度", "")
        w("追踪/进度与道具.md", f"# 进度与道具（{gt}）\n\n> 解谜推进 进度.总；搜寻得 flag.关键道具。\n\n"
          f"- 通关需 flag.关键道具；真相需 进度.总 ≥ {K}\n")
        w("追踪/结局表.md", f"# 结局表（{gt}）\n\n| 结局 | 条件 |\n|----|----|\n"
          f"| 结局/通关 | 有 flag.关键道具 |\n| 结局/真相 | 进度.总 ≥ {K} |\n| 结局/困住 | 其余 |\n")
    else:
        w("追踪/标志与好感.md", FLAG_LEDGER.format(rows="\n".join(
            f"| 好感.{h} | 对{h}的好感度 | 共通线分歧+各线相处+抉择 | 结局门 ≥{thresholds.get(h,'')} |" for h in heroines)))
        w("追踪/结局表.md", ENDING_TABLE.format(rows="\n".join(
            f"| 结局/true{h} | True End·{h} | 好感.{h} >= {thresholds.get(h,'')} | {h}线" for h in heroines) +
            "\n| 结局/bad | Bad End | 未达任一阈值 | 共享"))
        w("大纲/路线图.md", ROUTEMAP_DOC.format(common=COMMON_ROUTE, routes="、".join(f"{h}线" for h in heroines)))
    nvdir = os.path.join(base, ".nv"); os.makedirs(nvdir, exist_ok=True)
    gp = os.path.join(nvdir, "genre.txt")
    open(gp, "w", encoding="utf-8").write((gname or "galgame视觉小说") + "\n")
    cp = os.path.join(nvdir, "config.toml")
    if not os.path.exists(cp):
        open(cp, "w", encoding="utf-8").write(VN_PACE_CFG)


def print_bible_summary(bible, thresholds):
    m = bible.get("_meta", {}) or {}
    print(f"# 企划蓝图　《{m.get('title') or '未命名'}》 · 背景：{m.get('setting', DEFAULT_SETTING)}")
    print(f"  概念：{bible.get('concept','')}")
    print(f"  主题：{bible.get('theme','')}")
    print(f"  舞台：{bible.get('stage','')}")
    gt = m.get("gametype", "galgame恋爱")
    print(f"  类型：{gt}　规模：入口 {m.get('common','?')} 场 / 单元 {m.get('per_route','?')} 场\n")
    proto = bible.get("protagonist", {})
    print(f"主角 {proto.get('name','')}：{proto.get('desc','')}　（声口：{proto.get('voice','')}）\n")
    if gt == "侦探推理":
        print(f"案情：{bible.get('victim','')}")
        print(f"真相：{bible.get('truth','')}\n")
        for s in bible.get("suspects", []):
            print(f"■ {s.get('name','')}（嫌疑人{'·真凶' if s.get('is_culprit') else ''}）")
            print(f"   动机：{s.get('motive','')}　不在场：{s.get('alibi','')}")
            print(f"   线索：{s.get('clue','')}　红鲱鱼：{s.get('red_herring','')}\n")
        print(f"线索阈值(真相结局需达)：{thresholds.get('线索','')}")
    elif gt == "恐怖生存":
        th = bible.get("threat", {})
        print(f"■ 威胁 {th.get('name','')}：{th.get('nature','')}　规律/弱点：{th.get('rule','')}")
        print(f"真相：{bible.get('truth','')}")
        for c in bible.get("companions", []):
            print(f"   同伴 {c.get('name','')}：{c.get('fate','')}")
        print(f"\n生还/真相/惨死　理智阈值：{thresholds.get('理智','')}")
    elif gt == "多线抉择":
        print(f"核心两难：{bible.get('dilemma','')}\n光明/灰色/黑暗　信任阈值：{thresholds.get('信任','')}")
        for c in bible.get("characters", []):
            print(f"■ {c.get('name','')}（{c.get('stance','')}）牵涉：{c.get('stake','')}")
    elif gt == "养成模拟":
        print(f"属性阈值(练到顶)：{thresholds.get('属性','')}")
        for s in bible.get("stats", []):
            print(f"■ 属性 {s.get('name','')}：{s.get('desc','')} → 结局：{s.get('ending','')}")
    elif gt == "文字解谜":
        print(f"目标：{bible.get('goal','')}\n真相：{bible.get('truth','')}\n进度阈值：{thresholds.get('进度','')}")
        for p in bible.get("puzzles", []):
            print(f"■ {p.get('title','')}：{p.get('summary','')}（解法：{p.get('clue','')}）")
    else:
        for h in bible.get("heroines", []):
            print(f"■ {h.get('name','')}（{h.get('archetype','')}）　好感阈值 {thresholds.get(h.get('name'),'')}")
            print(f"   外貌：{h.get('appearance','')}｜声口：{h.get('voice','')}")
            print(f"   内核：{h.get('core','')}｜秘密：{h.get('secret','')}")
            print(f"   钩子→転：{h.get('setup','')} → {h.get('turn','')}")
            print(f"   True End：{h.get('true_end','')}\n")
        print(f"分歧选择：{bible.get('branch_prompt','')}")


def _ensure_proj(base):
    global ROOT, SCRIPT_DIR
    ROOT = os.path.abspath(base)
    SCRIPT_DIR = os.path.join(ROOT, "剧本")
    nvdir = os.path.join(ROOT, ".nv"); os.makedirs(nvdir, exist_ok=True)
    return os.path.join(nvdir, "vn_bible.json")


def cmd_gen(args):
    base = args.dir or ROOT
    biblep = _ensure_proj(base)
    subset = bool(args.scene or args.route)
    plan_only = getattr(args, "plan_only", False)
    from_bible = getattr(args, "from_bible", False)
    regen_plan = getattr(args, "regen_plan", False)
    pcli, wcli, cfg = _gen_clients(args)
    gname, gtext, _, _ = _load_presets(args.genre or "galgame视觉小说")
    have_bible = os.path.exists(biblep)

    # ---- 决定企划蓝图来源（两段式：plan → 审 → 正文）----
    if (subset or from_bible) and not have_bible:
        print("⚠ 没有企划蓝图 .nv/vn_bible.json。先出蓝图：nv vn gen --premise \"…\" --plan-only"); return

    reuse_plan = (subset or from_bible) or (have_bible and not regen_plan and not plan_only)
    if reuse_plan and have_bible and not regen_plan:
        bible = json.load(open(biblep, encoding="utf-8"))
        meta = bible.get("_meta", {})  # 复用场数/背景，避免子集重写造幽灵场景/串背景
        args.common = meta.get("common", args.common)
        args.per_route = meta.get("per_route", args.per_route)
        args.endings = meta.get("endings", getattr(args, "endings", "3"))
        args.gametype = meta.get("gametype", getattr(args, "gametype", "galgame恋爱"))  # 复用类型，别被 argparse 默认覆盖
        args.length_vn = meta.get("length", getattr(args, "length_vn", "中篇"))
        if not getattr(args, "setting", ""):
            args.setting = meta.get("setting", DEFAULT_SETTING)
        if args.gametype in GAL_LIKE and any(h.get("name") and not h.get("keepsake") for h in bible.get("heroines", [])):
            try:
                _ensure_keepsakes(bible, pcli, args.premise or bible.get("concept", ""))
                json.dump(bible, open(biblep, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                print("     ✓ 已为缺信物的女主补锚定唯一核心信物（写回蓝图）")
            except Exception:
                pass
    else:
        if not args.premise:
            print("⚠ 生成企划需要 --premise \"一句话设定\"（类型 --gametype；篇幅 --length；背景 --setting）"); return
        gt = getattr(args, "gametype", "") or "galgame恋爱"
        length = getattr(args, "length_vn", "") or "中篇"
        if gt != "galgame恋爱":   # 非 galgame：按篇幅倍率放大场数（galgame 在 gen_bible 里按富节拍自定）
            mult = LENGTH_PROFILE.get(length, LENGTH_PROFILE["中篇"])["mult"]
            args.common = max(1, round(args.common * mult)); args.per_route = max(2, round(args.per_route * mult))
        print(f"◆ 企划/分支蓝图（类型：{gt}，篇幅：{length}，planner={pcli[2]}，背景：{getattr(args,'setting','') or DEFAULT_SETTING}）…")
        bible = gen_bible(args, pcli)
        okkey = {"侦探推理": "suspects", "恐怖生存": "threat", "多线抉择": "crossroads",
                 "养成模拟": "rounds", "文字解谜": "puzzles", "线性主线": "main"}.get(gt, "heroines")
        if not bible.get(okkey):
            print(f"⚠ 企划生成失败（缺 {okkey}，JSON 解析为空）。检查模型/网络后重试。"); return
        hns = _hero_names(bible, args)
        bible["_meta"] = {"common": args.common, "per_route": args.per_route,
                          "heroines": hns, "title": args.title, "length": length,
                          "endings": getattr(args, "endings", "3"), "gametype": gt,
                          "setting": getattr(args, "setting", "") or DEFAULT_SETTING}
        if gt in GAL_LIKE:   # 存富节拍 beat-sheet，供 build_specs 与「框架」编辑器复用
            cb, rb = _galgame_beatsheet(hns, length)
            bible["_meta"]["beats"] = {"common": cb, "routes": {h: [dict(x) for x in rb] for h in hns}}
        json.dump(bible, open(biblep, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"     ✓ 蓝图已存 .nv/vn_bible.json（类型 {gt}·篇幅 {length}）\n")

    heroines = _hero_names(bible, args)
    # 按最终游戏类型载入对应题材语域（写作/审计/genre.txt 随类型走）
    gt_final = getattr(args, "gametype", "") or bible.get("_meta", {}).get("gametype", "galgame恋爱")
    gname, gtext, _, _ = _load_presets(GAMETYPE_GENRE.get(gt_final, args.genre or "galgame视觉小说"))
    _, thr_preview = build_specs(bible, args)

    # ---- plan-only：只出蓝图给作者审/改/换版，不烧正文 ----
    if plan_only:
        print_bible_summary(bible, thr_preview)
        print("\n— 选择空间 —")
        print("  · 满意 → 落地正文：nv vn gen --from-bible --dir " + base)
        print("  · 想换一版 → nv vn gen --premise \"…\" --plan-only --regen-plan --dir " + base)
        print("  · 想手改 → 直接编辑 .nv/vn_bible.json 后 --from-bible，或在 nv vn serve 的「企划」标签里改")
        return
    sname, settext = load_setting(getattr(args, "setting", "") or
                                  bible.get("_meta", {}).get("setting", DEFAULT_SETTING))
    specs, thresholds = build_specs(bible, args)
    by_id = {s["id"]: s for s in specs}

    # ---- 层2：事件大纲 + 伏笔表（给每场标叙事功能，设计贯穿伏笔的埋→收计划）----
    _gt = bible.get("_meta", {}).get("gametype", "galgame恋爱")
    if _gt in GAL_LIKE and not subset and not bible.get("_outline"):
        try:
            print("◆ 层2 事件大纲（叙事功能 + 贯穿伏笔规划，planner）…")
            ol = gen_outline(bible, specs, pcli)
            if ol.get("scenes") or ol.get("foreshadows"):
                bible["_outline"] = ol
                json.dump(bible, open(biblep, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                print(f"     ✓ {len(ol.get('scenes',{}))} 场标注功能，设计 {len(ol.get('foreshadows',[]))} 条伏笔(埋→收)")
        except Exception as e:
            print(f"     ⚠ 事件大纲跳过：{e}")

    # ---- 故事大纲(宏观·紧跟企划)：企划一出即生成，先行指导后续正文；落 .nv/synopsis.md ----
    synp = os.path.join(ROOT, ".nv", "synopsis.md")
    synlock = os.path.join(ROOT, ".nv", "synopsis.lock")
    if os.path.exists(synlock) and os.path.exists(synp):
        print("◆ 故事大纲已锁定🔒，保持不变（解锁后才会随企划更新）")
    elif _gt in GAL_LIKE and not subset and (regen_plan or plan_only or not os.path.exists(synp)):
        try:
            print("◆ 故事大纲（宏观指导·基于企划，planner）…")
            md = _gen_synopsis(bible, pcli)
            if md:
                open(synp, "w", encoding="utf-8").write(md + "\n")
                print("     ✓ 已生成 .nv/synopsis.md（工作室「企划→大纲」可看；写正文将据此保持整体方向）")
        except Exception as e:
            print(f"     ⚠ 故事大纲跳过：{e}")

    # ---- 设定详情(扩写关键事件/事物/角色/组织·紧跟大纲)：基于企划+大纲，写正文前置参照 ----
    detp = os.path.join(ROOT, ".nv", "details.md")
    detlock = os.path.join(ROOT, ".nv", "details.lock")
    if os.path.exists(detlock) and os.path.exists(detp):
        print("◆ 设定详情已锁定🔒，保持不变")
    elif _gt in GAL_LIKE and not subset and (regen_plan or plan_only or not os.path.exists(detp)):
        try:
            print("◆ 设定详情（扩写关键事件/事物/角色/组织·基于企划+大纲，planner）…")
            syn_md = open(synp, encoding="utf-8").read() if os.path.exists(synp) else ""
            dmd = _gen_details(bible, syn_md, pcli)
            if dmd:
                open(detp, "w", encoding="utf-8").write(dmd + "\n")
                print("     ✓ 已生成 .nv/details.md（写正文将据此统一设定）")
        except Exception as e:
            print(f"     ⚠ 设定详情跳过：{e}")
    # 设定速查→注入正文(统一口径)：从 details.md 提炼词条名+定位，存内存供 gen_body 用(不持久化)
    try:
        if os.path.exists(detp):
            draw = open(detp, encoding="utf-8").read()
            refs = []
            for it in re.split(r"(?m)^##\s+", draw):
                ls = [x.strip() for x in it.splitlines() if x.strip()]
                if ls and not ls[0].startswith("#"):
                    refs.append(ls[0] + ("：" + ls[1] if len(ls) > 1 else ""))
            bible["_refs"] = "；".join(refs)[:1100]
    except Exception:
        pass

    targets = specs
    if args.scene:
        targets = [s for s in specs if s["id"] == args.scene]
        if not targets:
            print(f"⚠ 找不到场景 {args.scene}。可选：{[s['id'] for s in specs][:12]}…"); return
    elif args.route:
        rt = args.route if args.route.endswith("线") or args.route in (COMMON_ROUTE, ENDING_ROUTE) else args.route + "线"
        targets = [s for s in specs if s["route"] == rt]
        if not targets:
            print(f"⚠ 路线 {rt} 无场景。可选路线：{sorted(set(s['route'] for s in specs))}"); return

    # ---- 单场多候选：生成 N 版给作者挑（选择空间）----
    nvar = max(1, getattr(args, "variants", 1) or 1)
    if args.scene and nvar > 1:
        s = targets[0]
        same = sorted([x for x in specs if x["route"] == s["route"]], key=lambda x: x["id"])
        idx = [x["id"] for x in same].index(s["id"])
        prev_sum = same[idx - 1]["summary"] if idx > 0 else ""
        next_sum = same[idx + 1]["summary"] if idx < len(same) - 1 else ""
        print(f"◆ 单场 {s['id']} 出 {nvar} 个候选（writer={wcli[2]}）…")
        with ThreadPoolExecutor(max_workers=min(nvar, 6)) as ex:
            futs = [ex.submit(gen_body, s, bible, prev_sum, next_sum, wcli, gtext, settext, sname, getattr(args, "dial", "")) for _ in range(nvar)]
            cands = [f.result() for f in futs]
        vdir = os.path.join(ROOT, ".nv", "variants"); os.makedirs(vdir, exist_ok=True)
        safe = s["id"].replace("/", "_")
        json.dump(cands, open(os.path.join(vdir, safe + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        for i, c in enumerate(cands):
            print(f"\n———— 候选 {i+1} ————\n{c[:280]}{'…' if len(c)>280 else ''}")
        path = find_scene_path(s["id"]) or os.path.join(SCRIPT_DIR, s["route"], scene_filename(s))
        _backup_write(path, assemble_scene(s, cands[0]))
        print(f"\n✓ 已先落用候选 1 → {os.path.relpath(path, ROOT)}（其余存 .nv/variants/{safe}.json）")
        print(f"  想换：编辑器 nv vn serve 里挑，或手动替换。")
        return

    changed_only = getattr(args, "changed", False)
    to_gen, kept = [], 0
    for s in targets:
        path = find_scene_path(s["id"]) or os.path.join(SCRIPT_DIR, s["route"], scene_filename(s))
        s["_path"] = path
        if os.path.exists(path):
            if changed_only:  # 仅当『企划指纹』变了才重写——保留未受设定改动影响的(含手改)场
                fm = parse_frontmatter(open(path, encoding="utf-8").read())
                if fm.get("指纹") == scene_fingerprint(s):
                    kept += 1; continue
            elif not (args.force or subset):
                continue
        to_gen.append(s)
    tag = f"（{kept} 场未受改动影响，保留）" if changed_only and kept else \
          ("（其余已存在，--force 覆盖）" if len(to_gen) < len(targets) and not changed_only else "")
    print(f"◆ Stage2 生成场景正文（writer={wcli[2]}，并发）：{len(to_gen)}/{len(targets)} 场{tag}")
    # 清理因改动而消失的旧场景文件（如改了女主名→旧线文件名变了）
    if changed_only or args.force:
        valid = set(s["id"] for s in specs)
        for p in glob.glob(os.path.join(SCRIPT_DIR, "*", "*.md")):
            route = os.path.basename(os.path.dirname(p))
            sid = parse_scene(route, p)["id"]
            if sid not in valid:
                _backup_write(p, open(p, encoding="utf-8").read())  # 备份后移除
                os.remove(p)
                print(f"     ✓ 移除失效场景 {sid}")

    bodies = {}
    entry_routes = (COMMON_ROUTE, "序章", "序", "案发", "开端")
    togen_ids = set(s["id"] for s in to_gen)
    groups = {}
    for s in specs:
        groups.setdefault(s["route"], []).append(s)
    for r in groups:
        groups[r].sort(key=lambda x: x["id"])

    def _scene_digest(b):   # 从已生成正文提炼承接摘要(防漂移：拿真实正文而非计划梗概)
        out = []
        for ln in (b or "").splitlines():
            t = ln.strip()
            if not t or t[0] in "@-*?#" or t.startswith(("---", "->", "场景:", "标题:", "路线:", "出场", "戏份", "指纹")) or "goto" in t:
                continue
            out.append(re.sub(r"（[^）]*）", "", t))
        txt = re.sub(r"\s+", " ", " ".join(out))
        return (txt[:110] + "…" + txt[-70:]) if len(txt) > 190 else txt

    def _body_for(s):   # 已生成→内存；已存在(不重写)→读文件；都没有→退回计划梗概
        if s["id"] in bodies:
            return bodies[s["id"]]
        p = s.get("_path") or find_scene_path(s["id"])
        if p and os.path.exists(p):
            return body_of(open(p, encoding="utf-8").read())
        return ""

    def _chain(scene_list):   # 一串场的滚动承接摘要(真实正文)
        out = []
        for x in scene_list:
            b = _body_for(x)
            d = _scene_digest(b) if b else (x.get("summary") or "")
            if d:
                out.append(f"{x['title']}:{d}")
        return "；".join(out[-10:])

    def _oarg(sid):
        ol = bible.get("_outline", {}) or {}
        oe = (ol.get("scenes", {}) or {}).get(sid, {}) or {}
        fmap = {f["id"]: f for f in ol.get("foreshadows", [])}
        return {"function": oe.get("function", ""),
                "plant": [fmap[i]["what"] for i in oe.get("plant", []) if i in fmap],
                "payoff": [fmap[i]["what"] for i in oe.get("payoff", []) if i in fmap]}

    def _gen_one(s, prior):
        same = groups[s["route"]]
        idx = [x["id"] for x in same].index(s["id"])
        prev_sum = same[idx - 1]["summary"] if idx > 0 else ""
        next_sum = same[idx + 1]["summary"] if idx < len(same) - 1 else ""
        bodies[s["id"]] = gen_body(s, bible, prev_sum, next_sum, wcli, gtext, settext, sname,
                                   dial=getattr(args, "dial", ""), prior=prior, outline=_oarg(s["id"]))
        print(f"     ✓ {s['id']}")

    # 阶段1：入口线(共通线)串行——每场拿前面"已写出的真实正文"承接
    entry_all = []
    for r in [x for x in groups if x in entry_routes]:
        for i, s in enumerate(groups[r]):
            if s["id"] in togen_ids:
                _gen_one(s, _chain(groups[r][:i]))
        entry_all += groups[r]
    # 阶段2：各分支线并发；线内串行(prior=入口线真实摘要 + 本线已写)
    def gen_line(r):
        for i, s in enumerate(groups[r]):
            if s["id"] in togen_ids:
                pr, tail = _chain(entry_all), _chain(groups[r][:i])
                _gen_one(s, (pr + "；" + tail) if (pr and tail) else (pr or tail))
    branch = [r for r in groups if r not in entry_routes and r != ENDING_ROUTE]
    if branch:
        with ThreadPoolExecutor(max_workers=min(len(branch), 6)) as ex:
            list(ex.map(gen_line, branch))
    # 阶段3：结局串行(prior=入口线 + 对应女主线的真实摘要)
    heroines_nm = _hero_names(bible, args)
    for s in groups.get(ENDING_ROUTE, []):
        if s["id"] not in togen_ids:
            continue
        owner = next((h for h in heroines_nm if h and h in s["id"]), None)
        _gen_one(s, _chain(list(entry_all) + groups.get((owner or "") + "线", [])))

    for s in to_gen:
        _backup_write(s["_path"], assemble_scene(s, bodies.get(s["id"], "")))
    if not subset:
        write_aux(bible, base, heroines, thresholds, gname)

    print(f"\n◆ Stage3 自动校验…")
    issues = check()
    crit = sum(1 for i in issues if i["severity"] == "critical")
    maj = sum(1 for i in issues if i["severity"] == "major")
    print(f"   {'✅ DAG 完整' if not (crit or maj) else f'⚠ 校验 {crit}🔴/{maj}🟠（nv vn validate 看详情）'}　"
          f"场景 {len(specs)} / 女主 {len(heroines)}")
    # ---- Stage4 收尾：去 AI 腔润色(deepseek) + 全局复检(报告)。整本生成时默认跑，--no-finish 跳过 ----
    if not subset and not changed_only and not getattr(args, "no_finish", False):
        try:
            print("\n◆ Stage4 去 AI 腔润色（清重复意象/口头禅，writer=polisher）…")
            sc_all, _, _ = scan()
            dr = run_deslop(sc_all, "", 10)
            print(f"   ✓ 润色 {dr['changed']} 场，降低重复" + (f"：{dr['touched']}" if dr.get('touched') else ""))
        except Exception as e:
            print(f"   ⚠ 润色跳过：{e}")
        try:
            print("◆ Stage4 全局复检（跨场矛盾 + 伏笔埋收，报告落 审稿记录/）…")
            cmd_polish(_api_args(dir=base))
        except Exception as e:
            print(f"   ⚠ 全局复检跳过：{e}")
    print(f"\n✅ 生成完成 → {base}")
    print(f"   ① nv use {base}")
    print(f"   ② 编辑器(随时改+看全流程)：nv vn serve   ｜  网页预览+txt：nv vn export --format both")
    print(f"   ③ 单场重写：nv vn gen --scene 莱线/02 --dir {base}　｜ 整线重写：nv vn gen --route 莱 --dir {base}")
    print("  ⚠ LLM Draft，请通读精修；女主声口/秘密以 设定/人物.md 为准。")


# ================= 本地工作室（Flask）：编辑 + 全流程浏览 + 校验 + 重写 =================
def _vn_projects():
    """列出工作区下所有 VN 剧本项目（同级目录，含 .nv/vn_bible.json 或 剧本/）。"""
    base = os.path.dirname(os.path.abspath(ROOT))
    out = []
    try:
        names = sorted(os.listdir(base))
    except Exception:
        names = []
    for name in names:
        p = os.path.join(base, name)
        if not os.path.isdir(p):
            continue
        biblep = os.path.join(p, ".nv", "vn_bible.json")
        scriptd = os.path.join(p, "剧本")
        if not (os.path.exists(biblep) or os.path.isdir(scriptd)):
            continue
        gt, title = "", name
        if os.path.exists(biblep):
            try:
                m = json.load(open(biblep, encoding="utf-8")).get("_meta", {})
                gt = m.get("gametype", ""); title = m.get("title") or name
            except Exception:
                pass
        nsc = len(glob.glob(os.path.join(scriptd, "*", "*.md"))) if os.path.isdir(scriptd) else 0
        out.append({"name": name, "path": os.path.abspath(p), "title": title, "gametype": gt,
                    "scenes": nsc, "current": os.path.abspath(p) == os.path.abspath(ROOT)})
    return out, base


def find_scene_path(sid):
    """按场景ID找到现有 .md 文件路径；找不到返回 None。"""
    route = sid.split("/", 1)[0]
    for p in glob.glob(os.path.join(SCRIPT_DIR, route, "*.md")):
        s = parse_scene(route, p)
        if s["id"] == sid:
            return p
    return None


def new_scene_path(sid, title):
    route, tok = sid.split("/", 1)
    safe = re.sub(r'[\\/:*?"<>|]', "", title or tok)[:20] or tok
    return os.path.join(SCRIPT_DIR, route, f"{tok}-{safe}.md")


def flow_data():
    scenes, ids, routes = scan()
    start = start_id(scenes, ids)
    data = {"start": start, "routes": routes, "scenes": {}, "order": []}
    for s in sorted(scenes, key=lambda x: (routes.index(x["route"]), x["id"])):
        data["order"].append(s["id"])
        data["scenes"][s["id"]] = {"id": s["id"], "route": s["route"], "title": s["title"],
                                   "lines": s["lines"], "edges": s["edges"], "fx": s["fx"],
                                   "isEnd": s["is_end"] or s["explicit_end"]}
    return data


def cmd_serve(args):
    try:
        from flask import Flask, request, jsonify
    except Exception:
        print("需要 flask：用 nv vn serve（已带 --with flask）或 pip install flask"); return
    app = Flask(__name__)
    title = book_title()
    UNDO = []   # 撤销栈：每个破坏性操作前快照受影响文件

    def _remember():
        try:
            open(nvlib.tpath(".vn_last"), "w", encoding="utf-8").write(os.path.abspath(ROOT))
        except Exception:
            pass
    _remember()

    def _snap(label, paths):
        items = []
        for p in paths:
            items.append({"path": p, "before": open(p, encoding="utf-8").read() if os.path.exists(p) else None})
        UNDO.append({"label": label, "kind": "files", "items": items})
        if len(UNDO) > 40:
            UNDO.pop(0)

    def _snap_all(label):
        _snap(label, [s["path"] for s in scan()[0]])

    @app.route("/api/undostack")
    def api_undostack():
        return jsonify({"n": len(UNDO), "last": UNDO[-1]["label"] if UNDO else ""})

    @app.route("/api/undo", methods=["POST"])
    def api_undo():
        if not UNDO:
            return jsonify({"ok": False, "err": "没有可撤销的操作了"})
        e = UNDO.pop()
        if e["kind"] == "move":
            import shutil
            if os.path.exists(e["src"]):
                return jsonify({"ok": False, "err": "原位置已存在同名项目，无法撤销"})
            shutil.move(e["dest"], e["src"]); _ensure_proj(e["src"])
            return jsonify({"ok": True, "label": e["label"], "switched": e["src"]})
        for it in e["items"]:
            if it["before"] is None:
                if os.path.exists(it["path"]):
                    os.remove(it["path"])
            else:
                os.makedirs(os.path.dirname(it["path"]), exist_ok=True)
                open(it["path"], "w", encoding="utf-8").write(it["before"])
        return jsonify({"ok": True, "label": e["label"]})

    @app.route("/api/varop", methods=["POST"])
    def api_varop():
        d = request.get_json(force=True)
        op, old, new = d.get("op", ""), d.get("old", ""), d.get("new", "").strip()
        if not old or (op == "rename" and not new):
            return jsonify({"ok": False, "err": "参数不全"})
        scenes = scan()[0]
        _snap_all(f"变量{op} {old}")
        is_flag = old.startswith("flag.")
        cnt = 0
        for s in scenes:
            raw = open(s["path"], encoding="utf-8").read()
            if op == "rename":
                if old in raw:
                    cnt += raw.count(old); open(s["path"], "w", encoding="utf-8").write(raw.replace(old, new))
            else:  # remove：删独立 fx 行 / 删引用它的条件行 / 从选项里剥掉该效果
                out, ch = [], False
                for ln in raw.split("\n"):
                    if old not in ln:
                        out.append(ln); continue
                    st = ln.strip()
                    if re.match(r"^" + re.escape(old) + r"\s*([+\-]\s*\d+|=\s*\S+)?\s*$", st):
                        ch = True; cnt += 1; continue          # 独立 fx 行 → 删
                    if st.startswith("?"):
                        ch = True; cnt += 1; continue          # 引用它的条件跳转 → 删该边
                    new_ln = re.sub(r"\s*->\s*" + re.escape(old) + r"\s*[+\-]\s*\d+", "", ln)  # 选项里剥效果
                    if new_ln != ln:
                        ch = True; cnt += 1; out.append(new_ln)
                    else:
                        out.append(ln)
                if ch:
                    open(s["path"], "w", encoding="utf-8").write("\n".join(out))
        return jsonify({"ok": True, "count": cnt})

    @app.route("/")
    def index():
        return STUDIO_HTML.replace("__TITLE__", html.escape(title))

    @app.route("/api/flow")
    def api_flow():
        return jsonify(flow_data())

    @app.route("/api/validate")
    def api_validate():
        iss = check()
        c = {"critical": 0, "major": 0, "minor": 0}
        for i in iss:
            c[i["severity"]] += 1
        return jsonify({"counts": c, "issues": iss})

    @app.route("/api/scene")
    def api_scene():
        sid = request.args.get("id", "")
        p = find_scene_path(sid)
        if not p:
            return jsonify({"id": sid, "raw": "", "exists": False})
        return jsonify({"id": sid, "raw": open(p, encoding="utf-8").read(), "exists": True})

    @app.route("/api/save", methods=["POST"])
    def api_save():
        d = request.get_json(force=True)
        sid, raw = d.get("id", ""), d.get("raw", "")
        if "/" not in sid:
            return jsonify({"ok": False, "err": "场景ID须形如 共通线/01"})
        p = find_scene_path(sid) or new_scene_path(sid, d.get("title", ""))
        if not d.get("silent"):   # autosave 每场首存才进撤销栈，后续静默存盘(仍自动备份)
            _snap(("编辑" if os.path.exists(p) else "新建") + " " + sid, [p])
        _backup_write(p, raw if raw.endswith("\n") else raw + "\n")
        return jsonify({"ok": True, "path": os.path.relpath(p, ROOT)})

    def _specs_from_bible():
        biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
        if not os.path.exists(biblep):
            return None, None, None
        bible = json.load(open(biblep, encoding="utf-8"))

        class A:
            heroines = ""; common = 4; per_route = 5; endings = "3"
        a = A()
        _m = bible.get("_meta", {})
        a.common = _m.get("common", 4); a.per_route = _m.get("per_route", 5)
        a.endings = _m.get("endings", "3")
        a.heroines = ",".join(_hero_names(bible, a))
        specs, thr = build_specs(bible, a)
        return bible, specs, a

    @app.route("/api/gen", methods=["POST"])
    def api_gen():
        d = request.get_json(force=True)
        sid = d.get("id", "")
        dial = d.get("dial", "")
        nvar = max(1, int(d.get("variants", 1) or 1))
        bible, specs, _ = _specs_from_bible()
        if specs is None:
            return jsonify({"ok": False, "err": "没有企划蓝图，先在『企划』标签生成或 nv vn gen"})
        spec = next((s for s in specs if s["id"] == sid), None)
        if not spec:
            return jsonify({"ok": False, "err": f"蓝图里没有场景 {sid}（可能是手加的场景，请手动编辑）"})
        _gt = bible.get("_meta", {}).get("gametype", "galgame恋爱")
        gname, gtext, _, _ = _load_presets(GAMETYPE_GENRE.get(_gt, "galgame视觉小说"))
        sname, settext = load_setting(bible.get("_meta", {}).get("setting", DEFAULT_SETTING))
        cfg = nvlib.load_keys()
        wprov = args.writer or nvlib.conf("models", "writer", "deepseek")
        wc, wm = nvlib.client_for(cfg, wprov)
        same = sorted([x for x in specs if x["route"] == spec["route"]], key=lambda x: x["id"])
        idx = [x["id"] for x in same].index(sid)
        prev_sum = same[idx - 1]["summary"] if idx > 0 else ""
        next_sum = same[idx + 1]["summary"] if idx < len(same) - 1 else ""
        with ThreadPoolExecutor(max_workers=min(nvar, 4)) as ex:
            futs = [ex.submit(gen_body, spec, bible, prev_sum, next_sum, (wc, wm, wprov), gtext, settext, sname, dial) for _ in range(nvar)]
            bodies = [f.result() for f in futs]
        cands = [assemble_scene(spec, b) for b in bodies]
        if nvar == 1:  # 单版直接写回
            p = find_scene_path(sid) or new_scene_path(sid, spec["title"])
            _backup_write(p, cands[0])
            return jsonify({"ok": True, "raw": open(p, encoding="utf-8").read()})
        return jsonify({"ok": True, "variants": cands})   # 多版返回候选，前端挑了再 /api/save

    @app.route("/api/next")
    def api_next():
        return jsonify(status_data())

    @app.route("/api/llm-status")
    def api_llm_status():
        try:
            cfg = nvlib.load_keys()
            return jsonify({"deepseek": bool(cfg.get("DEEPSEEK_API_KEY")), "openai": bool(cfg.get("OPENAI_API_KEY"))})
        except SystemExit:
            return jsonify({"deepseek": False, "openai": False})
        except Exception:
            return jsonify({"deepseek": False, "openai": False})

    @app.route("/api/diagnose")
    def api_diagnose():
        # 友好语言的诊断（基于确定性校验），标出会导致全流程/试玩跑不通的硬伤
        iss = check()
        scenes, ids, routes = scan()
        breakers = [i for i in iss if i["severity"] in ("critical", "major")]
        runnable = not breakers
        return jsonify({"runnable": runnable, "issues": iss, "scenes": len(scenes),
                        "breakers": len(breakers)})

    @app.route("/api/quickfix", methods=["POST"])
    def api_quickfix():
        d = request.get_json(force=True)
        action = d.get("action", "")
        scenes, ids, routes = scan()
        start = start_id(scenes, ids)
        _snap_all("一键修复 " + action)
        fixed = 0
        if action == "dangling":   # 删掉指向不存在场景的跳转/选项（这是"跑不通"的头号原因）
            for s in scenes:
                raw = open(s["path"], encoding="utf-8").read()
                out, changed = [], False
                for ln in raw.split("\n"):
                    mt = RE_GOTO_TARGET.findall(ln)
                    if mt:
                        tgt = norm_target(mt[-1], s["route"], ids)
                        if tgt not in ids:
                            changed = True; fixed += 1; continue
                    out.append(ln)
                if changed:
                    _backup_only(s["path"]); open(s["path"], "w", encoding="utf-8").write("\n".join(out))
        elif action == "deadend":  # 非结局却无出口 → 标 @end 收尾
            for s in scenes:
                if not s["edges"] and not (s["is_end"] or s["explicit_end"]):
                    raw = open(s["path"], encoding="utf-8").read().rstrip()
                    _backup_only(s["path"]); open(s["path"], "w", encoding="utf-8").write(raw + "\n\n@end\n"); fixed += 1
        elif action == "orphans":  # 从起点不可达的孤儿场景 → 备份后移除
            seen = reachable(start, ids)
            for s in scenes:
                if s["id"] not in seen and s["id"] != start:
                    _backup_only(s["path"]); os.remove(s["path"]); fixed += 1
        return jsonify({"ok": True, "fixed": fixed})

    @app.route("/api/repair", methods=["POST"])
    def api_repair():
        try:
            cfg = nvlib.load_keys()
        except SystemExit:
            return jsonify({"ok": False, "err": "未接入大模型（缺 .keys.env），自动修复不可用"})
        if not (cfg.get("DEEPSEEK_API_KEY") or cfg.get("OPENAI_API_KEY")):
            return jsonify({"ok": False, "err": "未接入大模型，自动修复不可用"})
        scenes, ids, routes = scan()
        start = start_id(scenes, ids)
        valid = sorted(ids.keys())
        # 收集悬空目标
        dangling = []
        for s in scenes:
            for e in s["edges"]:
                if e["to"] not in ids:
                    dangling.append({"scene": s["id"], "bad": e["to"], "via": e["via"], "label": e.get("label", "")})
        seen = reachable(start, ids)
        orphans = [s["id"] for s in scenes if s["id"] not in seen and s["id"] != start]
        if not dangling and not orphans:
            return jsonify({"ok": True, "applied": 0, "msg": "没有发现会导致跑不通的结构硬伤。"})
        prov = nvlib.conf("models", "reporter", "openai") if cfg.get("OPENAI_API_KEY") else "deepseek"
        cc, mm = nvlib.client_for(cfg, prov)
        listing = "\n".join(f"- {s['id']} 〔{s['title']}〕 → {[e['to'] for e in s['edges']] or '[END]'}" for s in scenes)
        sysp = ("你是互动剧本的结构修复器。给定全部场景与其跳转，以及'悬空跳转/孤儿场景'问题，"
                "**只输出 JSON 数组**的修复指令，让流程从起点可达所有结局、没有断点。"
                "每条指令：{\"scene\":\"在哪个场景改\",\"op\":\"remap\"或\"link\",\"bad\":\"原错误目标(remap用)\",\"to\":\"改成的合法场景ID\"}。"
                "remap=把悬空跳转改到一个合理的现有场景；link=从某现有场景新增一条到孤儿场景的顺序跳转(scene=父场景,to=孤儿)。"
                "目标必须是下列合法ID之一。")
        user = (f"合法场景ID：{valid}\n起点：{start}\n\n全部场景与跳转：\n{listing}\n\n"
                f"悬空跳转：{dangling}\n孤儿场景：{orphans}\n\n输出修复指令 JSON 数组。")
        raw = nvlib.chat(cc, mm, sysp, user, temperature=0.2)
        edits = nvlib.extract_json(raw, kind="array") or []
        if edits:
            _snap_all("智能修复")
        applied = 0
        for ed in edits:
            sid = ed.get("scene"); to = ed.get("to"); op = ed.get("op"); bad = ed.get("bad", "")
            if to not in ids or sid not in ids:
                continue
            p = find_scene_path(sid)
            if not p:
                continue
            rawf = open(p, encoding="utf-8").read()
            if op == "remap" and bad:
                new = re.sub(r"(?<![\w/])" + re.escape(bad) + r"(?![\w/])", to, rawf)
                if new != rawf:
                    _backup_only(p); open(p, "w", encoding="utf-8").write(new); applied += 1
            elif op == "link":
                _backup_only(p); open(p, "w", encoding="utf-8").write(rawf.rstrip() + f"\n\n-> goto {to}\n"); applied += 1
        return jsonify({"ok": True, "applied": applied, "dangling": len(dangling), "orphans": len(orphans)})

    @app.route("/api/repcheck")
    def api_repcheck():
        scenes, _, _ = scan()
        return jsonify(repcheck_report(scenes))

    @app.route("/api/deslop", methods=["POST"])
    def api_deslop():
        d = request.get_json(force=True, silent=True) or {}
        scenes, _, _ = scan()
        if not scenes:
            return jsonify({"ok": False, "err": "无场景"})
        _snap_all("润色去重")
        try:
            res = run_deslop(scenes, args.writer or "", int(d.get("max", 8) or 8))
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        return jsonify({"ok": True, **res})

    @app.route("/api/layout", methods=["GET", "POST"])
    def api_layout():
        lp = os.path.join(ROOT, ".nv", "vn_layout.json")
        if request.method == "POST":
            d = request.get_json(force=True)
            os.makedirs(os.path.dirname(lp), exist_ok=True)
            json.dump(d.get("pos", {}), open(lp, "w", encoding="utf-8"), ensure_ascii=False)
            return jsonify({"ok": True})
        return jsonify(json.load(open(lp, encoding="utf-8")) if os.path.exists(lp) else {})

    @app.route("/api/meta")
    def api_meta():
        scenes, _, _ = scan()
        return jsonify({"gametypes": GAMETYPES, "settings": available_settings(),
                        "default_setting": DEFAULT_SETTING, "title": book_title(),
                        "hasScenes": bool(scenes), "root": ROOT})

    @app.route("/api/names", methods=["POST"])
    def api_names():
        d = request.get_json(force=True)
        try:
            names = gen_names(d.get("n", 10), d.get("gender", ""), d.get("gametype", "galgame恋爱"),
                              d.get("setting", ""), d.get("premise", ""), d.get("kind", "char"))
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        return jsonify({"ok": True, "names": names})

    @app.route("/api/create", methods=["POST"])
    def api_create():
        d = request.get_json(force=True)
        if not d.get("premise"):
            return jsonify({"ok": False, "err": "请填写一句话设定"})
        cast = [c for c in (d.get("cast") or []) if c.get("name")]
        ns = _api_args(dir=ROOT, premise=d.get("premise", ""), gametype=d.get("gametype", "galgame恋爱"),
                       setting=d.get("setting", ""), title=d.get("title", ""),
                       common=int(d.get("common", 4) or 4), per_route=int(d.get("per_route", 5) or 5),
                       endings=str(d.get("endings", "3")), cast=cast or None,
                       length_vn=d.get("length", "中篇"),
                       heroines=",".join(c["name"] for c in cast),
                       regen_plan=True, plan_only=True)
        try:
            cmd_gen(ns)
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
        if not os.path.exists(biblep):
            return jsonify({"ok": False, "err": "企划生成失败（检查模型/网络）"})
        return jsonify({"ok": True})

    @app.route("/api/build", methods=["POST"])
    def api_build():
        d = request.get_json(force=True, silent=True) or {}
        changed = bool(d.get("changed"))
        ns = _api_args(dir=ROOT, from_bible=True, force=not changed, changed=changed)
        try:
            cmd_gen(ns)
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        return jsonify({"ok": True})

    # ---- 多项目：列出 / 切换 / 新建（同时写很多剧本）----
    @app.route("/api/projects")
    def api_projects():
        ps, base = _vn_projects()
        return jsonify({"projects": ps, "base": base, "current": os.path.abspath(ROOT)})

    @app.route("/api/switch", methods=["POST"])
    def api_switch():
        d = request.get_json(force=True)
        p = d.get("path", "")
        if not os.path.isdir(p):
            return jsonify({"ok": False, "err": "目录不存在：" + p})
        _ensure_proj(p); _remember()
        return jsonify({"ok": True, "root": os.path.abspath(ROOT), "title": book_title()})

    @app.route("/api/merge", methods=["POST"])
    def api_merge():
        d = request.get_json(force=True)
        paths = [p for p in (d.get("paths") or []) if p]
        title = (d.get("title") or "拼接长剧本").strip()
        srcs = [p for p in paths if os.path.isdir(os.path.join(p, "剧本"))]
        if len(srcs) < 2:
            return jsonify({"ok": False, "err": "至少选 2 个含场景的项目"})
        base = os.path.dirname(os.path.abspath(ROOT))
        safe = re.sub(r'[\\/:*?"<>|]', "", title) or "拼接长剧本"
        into = os.path.join(base, safe)
        if os.path.exists(os.path.join(into, "剧本")):
            return jsonify({"ok": False, "err": "目标项目已存在：" + safe})
        try:
            total = merge_projects(srcs, into, title)
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        if not total:
            return jsonify({"ok": False, "err": "没拼出场景"})
        _ensure_proj(into); _remember()
        return jsonify({"ok": True, "scenes": total, "root": os.path.abspath(ROOT), "title": book_title()})

    def _backup_only(p):
        import shutil
        bdir = os.path.join(SCRIPT_DIR, ".backup"); os.makedirs(bdir, exist_ok=True)
        rel = os.path.relpath(p, SCRIPT_DIR).replace(os.sep, "_")
        try:
            shutil.copy2(p, os.path.join(bdir, rel + ".del.bak"))
        except Exception:
            pass

    @app.route("/api/delscene", methods=["POST"])
    def api_delscene():
        d = request.get_json(force=True)
        p = find_scene_path(d.get("id", ""))
        if not p:
            return jsonify({"ok": False, "err": "找不到该场景文件"})
        _snap("删除场景 " + d.get("id", ""), [p])
        _backup_only(p); os.remove(p)
        return jsonify({"ok": True})

    @app.route("/api/deledge", methods=["POST"])
    def api_deledge():
        d = request.get_json(force=True)
        src, to, via, label = d.get("src", ""), d.get("to", ""), d.get("via", ""), d.get("label", "")
        p = find_scene_path(src)
        if not p:
            return jsonify({"ok": False, "err": "找不到起点场景"})
        raw = open(p, encoding="utf-8").read()
        out, removed = [], False
        for ln in raw.split("\n"):
            s = ln.strip()
            hit = False
            if not removed and to and to in s and ("goto" in s.lower() or "->" in s or "=>" in s or "跳转" in s):
                if via == "cond" and s.startswith("?"):
                    hit = True
                elif via == "choice" and (s.startswith("-") or s.startswith("•")):
                    hit = True
                elif via == "seq" and re.match(r"^(?:->|=>|goto|跳转)", s, re.I):
                    hit = True
                elif not via:
                    hit = True
                if hit and label and label not in s:
                    hit = False
            if hit:
                removed = True; continue
            out.append(ln)
        if not removed:
            return jsonify({"ok": False, "err": "没找到匹配的连线(可在编辑器手删)"})
        _snap("删除连线 " + src + "→" + to, [p])
        _backup_only(p); open(p, "w", encoding="utf-8").write("\n".join(out))
        return jsonify({"ok": True})

    @app.route("/api/delproject", methods=["POST"])
    def api_delproject():
        import shutil
        d = request.get_json(force=True)
        p = os.path.abspath(d.get("path", ""))
        ps, base = _vn_projects()
        if os.path.dirname(p) != os.path.abspath(base) or not os.path.isdir(p):
            return jsonify({"ok": False, "err": "只能删除本工作区内的项目"})
        trash = os.path.join(base, ".trash"); os.makedirs(trash, exist_ok=True)
        name = os.path.basename(p); dest = os.path.join(trash, name); i = 1
        while os.path.exists(dest):
            dest = os.path.join(trash, f"{name}_{i}"); i += 1
        was_current = (p == os.path.abspath(ROOT))
        shutil.move(p, dest)
        UNDO.append({"label": "删除项目 " + name, "kind": "move", "src": p, "dest": dest})
        switched = None
        if was_current:
            rem, _ = _vn_projects()
            if rem:
                _ensure_proj(rem[0]["path"]); switched = rem[0]["path"]
        return jsonify({"ok": True, "trash": os.path.relpath(dest, base), "switched": switched})

    @app.route("/api/import", methods=["POST"])
    def api_import():
        d = request.get_json(force=True)
        text = (d.get("text") or "").strip()
        convert = d.get("convert", True)
        if not text:
            return jsonify({"ok": False, "err": "请粘贴或上传剧本文本"})
        segs = _segment_script(text)
        if not segs:
            return jsonify({"ok": False, "err": "没解析出场景"})
        truncated = len(segs) > 400
        if truncated:
            segs = segs[:400]
        append = bool(d.get("append"))
        route = "正文"
        # 追加模式：续上已有 正文/ 的编号，并把原最后一场接到新首场（分批续传长剧本）
        existing = []
        if append:
            for p in glob.glob(os.path.join(SCRIPT_DIR, route, "*.md")):
                t = parse_scene(route, p)["id"].split("/", 1)[1]
                if t.isdigit():
                    existing.append((int(t), p))
            existing.sort()
        startn = (existing[-1][0] + 1) if existing else 1
        cfg = nvlib.load_keys()
        wc, wm = nvlib.client_for(cfg, args.writer or nvlib.conf("models", "writer", "deepseek"))

        def conv(seg):
            if not convert:
                return seg["body"]
            r = nvlib.chat(wc, wm, IMPORT_SYS, seg["body"][:4500], temperature=0.3)
            return (r if r and not r.startswith("__ERROR__") else seg["body"])
        bodies = [None] * len(segs)
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(conv, s): i for i, s in enumerate(segs)}
            for f in as_completed(futs):
                bodies[futs[f]] = f.result()
        n = len(segs)
        for i, (seg, body) in enumerate(zip(segs, bodies)):
            num = startn + i
            b = (body or seg["body"] or "").strip()
            has_wiring = bool(re.search(r"(?m)^\s*(\*\s|->|=>|goto|\?\s|@end)", "\n" + b))
            spec = {"id": f"{route}/{num:03d}", "route": route, "title": (seg["title"] or f"场景{num}")[:20],
                    "beat": "日常", "on_stage": [], "fx": [],
                    "tail": [] if has_wiring else ([f"-> goto {route}/{num+1:03d}"] if i < n - 1 else ["@end"])}
            p = os.path.join(SCRIPT_DIR, route, scene_filename(spec))
            _snap("导入 " + spec["id"], [p])
            _backup_write(p, assemble_scene(spec, _dekana_directives(b)))
        # 追加：把原最后一场的 @end 改成 goto 新首场，串成连续
        if append and existing:
            lp = existing[-1][1]
            lraw = open(lp, encoding="utf-8").read()
            if re.search(r"(?m)^\s*@end\s*$", lraw):
                _snap("接续 " + os.path.basename(lp), [lp])
                _backup_write(lp, re.sub(r"(?m)^\s*@end\s*$", f"-> goto {route}/{startn:03d}", lraw))
        if not append:
            biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
            meta = {"gametype": "galgame恋爱", "title": (d.get("title") or "导入剧本"),
                    "length": "中篇", "setting": d.get("setting") or DEFAULT_SETTING, "imported": True}
            json.dump({"_meta": meta, "concept": "（导入的剧本）", "protagonist": {}}, open(biblep, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            open(os.path.join(ROOT, ".nv", "genre.txt"), "w", encoding="utf-8").write("galgame视觉小说\n")
        return jsonify({"ok": True, "scenes": n, "truncated": truncated, "from": startn})

    @app.route("/api/newproject", methods=["POST"])
    def api_newproject():
        d = request.get_json(force=True)
        name = re.sub(r'[\\/:*?"<>|]', "", (d.get("name", "") or "").strip())
        if not name:
            return jsonify({"ok": False, "err": "请填项目名"})
        _, base = _vn_projects()
        p = os.path.join(base, name)
        if os.path.exists(p) and (os.path.isdir(os.path.join(p, "剧本")) or os.path.exists(os.path.join(p, ".nv", "vn_bible.json"))):
            return jsonify({"ok": False, "err": "已存在同名剧本项目：" + name})
        os.makedirs(os.path.join(p, ".nv"), exist_ok=True)
        os.makedirs(os.path.join(p, "剧本"), exist_ok=True)   # 让空项目也能在切换器里列出/删除
        _ensure_proj(p)
        return jsonify({"ok": True, "root": os.path.abspath(ROOT), "name": name})

    @app.route("/api/export", methods=["POST"])
    def api_export():
        scenes, ids, routes = scan()
        if not scenes:
            return jsonify({"ok": False, "err": "无场景"})
        t = book_title()
        outdir = os.path.join(ROOT, f"{t}剧本")
        export_txt(scenes, routes, outdir, t)
        n = export_storylines(scenes, ids, outdir, t)
        export_web(scenes, ids, routes, outdir, t)
        export_unity(scenes, ids, routes, outdir, t)
        return jsonify({"ok": True, "dir": os.path.relpath(outdir, ROOT), "storylines": n, "unity": True})

    @app.route("/api/bible", methods=["GET", "POST"])
    def api_bible():
        biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
        if request.method == "POST":
            d = request.get_json(force=True)
            try:
                obj = d.get("bible") if isinstance(d.get("bible"), dict) else json.loads(d.get("raw", "{}"))
            except Exception as e:
                return jsonify({"ok": False, "err": f"JSON 解析失败：{e}"})
            _snap("改企划", [biblep])
            json.dump(obj, open(biblep, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            return jsonify({"ok": True})
        if not os.path.exists(biblep):
            return jsonify({"exists": False, "raw": ""})
        return jsonify({"exists": True, "raw": open(biblep, encoding="utf-8").read()})

    @app.route("/api/doctor")
    def api_doctor():
        route = request.args.get("route", "")
        sid = request.args.get("scene", "")
        scenes, ids, routes = scan()
        if sid:
            ss = [s for s in scenes if s["id"] == sid]; label = sid
        elif route:
            rt = route if route.endswith("线") or route in (COMMON_ROUTE, ENDING_ROUTE) else route + "线"
            ss = [s for s in scenes if s["route"] == rt]; label = rt
        else:
            return jsonify({"ok": False, "err": "给 route 或 scene"})
        if not ss:
            return jsonify({"ok": False, "err": f"{label} 无场景"})
        biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
        bible = json.load(open(biblep, encoding="utf-8")) if os.path.exists(biblep) else {}
        hmap = {h.get("name"): h for h in bible.get("heroines", [])}
        cfg = nvlib.load_keys()
        prov = args.writer or nvlib.conf("models", "auditor", "deepseek")
        cc, mm = nvlib.client_for(cfg, prov)
        ss = sorted(ss, key=lambda x: x["id"])
        h = label[:-1] if label.endswith("线") else None
        hero = hmap.get(h, {})
        ctx = (f"\n【这条线女主】{h}：内核 {hero.get('core','')}｜秘密 {hero.get('secret','')}｜転 {hero.get('turn','')}") if hero else ""
        body = "\n\n".join(f"== {s['id']} 〔{s['title']}〕 ==\n" +
                           "\n".join(line_to_text(ln) for ln in s["lines"] if line_to_text(ln)) for s in ss)
        rep = nvlib.chat(cc, mm, DOCTOR_SYS, f"范围【{label}】，按场顺序{ctx}\n\n{body[:9000]}\n\n按四维诊断给可落地改法。", temperature=0.4)
        return jsonify({"ok": True, "report": rep, "label": label})

    @app.route("/api/genroute", methods=["POST"])
    def api_genroute():
        import argparse as _ap
        d = request.get_json(force=True) or {}
        r = (d.get("route") or "").strip()
        if not r:
            return jsonify({"ok": False, "err": "缺 route"})
        if not os.path.exists(os.path.join(ROOT, ".nv", "vn_bible.json")):
            return jsonify({"ok": False, "err": "还没有企划蓝图，先用向导/企划生成"})
        a = _api_args(route=r, dir=ROOT, force=True)
        try:
            cmd_gen(a)
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        scenes, _, _ = scan()
        n = len([s for s in scenes if s["route"] == r])
        return jsonify({"ok": True, "scenes": n, "route": r})

    @app.route("/api/synopsis", methods=["GET", "POST"])
    def api_synopsis():
        p = os.path.join(ROOT, ".nv", "synopsis.md")
        lock = os.path.join(ROOT, ".nv", "synopsis.lock")
        if request.method == "GET":
            if os.path.exists(p):
                return jsonify({"ok": True, "exists": True, "md": open(p, encoding="utf-8").read(),
                                "locked": os.path.exists(lock)})
            return jsonify({"ok": True, "exists": False, "locked": os.path.exists(lock)})
        d = request.get_json(force=True) or {}
        act = d.get("action", "regen")
        if act == "lock":
            open(lock, "w").write("1"); return jsonify({"ok": True, "locked": True})
        if act == "unlock":
            if os.path.exists(lock):
                os.remove(lock)
            return jsonify({"ok": True, "locked": False})
        if act == "save":   # 手动编辑保存(不重新生成)
            _snap("改大纲", [p])
            open(p, "w", encoding="utf-8").write((d.get("md", "") or "").strip() + "\n")
            return jsonify({"ok": True, "md": open(p, encoding="utf-8").read(), "locked": os.path.exists(lock)})
        if act == "to_bible":   # 把手改后的大纲变化回流到企划(LLM)
            biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
            if not os.path.exists(biblep) or not os.path.exists(p):
                return jsonify({"ok": False, "err": "缺企划或大纲"})
            try:
                bible = json.load(open(biblep, encoding="utf-8"))
                cfg = nvlib.load_keys()
                pc, pm = nvlib.client_for(cfg, nvlib.conf("models", "reporter", "openai"))
                cur = json.dumps({"concept": bible.get("concept"), "theme": bible.get("theme"),
                                  "heroines": [{"name": h.get("name"), "setup": h.get("setup"), "turn": h.get("turn"),
                                                "knife": h.get("knife"), "true_end": h.get("true_end"),
                                                "good_end": h.get("good_end")} for h in bible.get("heroines", [])]},
                                 ensure_ascii=False)
                sysd = ("你是剧本企划编辑。下面给你【当前企划关键字段】和【作者改过的故事大纲】。"
                        "请只把大纲里**与企划冲突或新增的关键设定**回填进企划字段(concept/theme/各女主的 setup/turn/knife/true_end/good_end)，"
                        "**没提到的字段保持原值不变**。只输出 JSON：{\"concept\":..,\"theme\":..,\"heroines\":[{\"name\":..,\"setup\":..,\"turn\":..,\"knife\":..,\"true_end\":..,\"good_end\":..}]}")
                out = nvlib.chat(pc, pm, sysd, f"【当前企划】{cur}\n\n【改过的大纲】\n{open(p,encoding='utf-8').read()[:5000]}", temperature=0.3)
                patch = nvlib.extract_json(out, kind="object") or {}
                if patch.get("concept"):
                    bible["concept"] = patch["concept"]
                if patch.get("theme"):
                    bible["theme"] = patch["theme"]
                hp = {h.get("name"): h for h in patch.get("heroines", [])}
                for h in bible.get("heroines", []):
                    q = hp.get(h.get("name"))
                    if q:
                        for k in ("setup", "turn", "knife", "true_end", "good_end"):
                            if q.get(k):
                                h[k] = q[k]
                _snap("大纲回流企划", [biblep])
                json.dump(bible, open(biblep, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                return jsonify({"ok": True, "msg": "已把大纲的改动同步回企划（人物 setup/转折/结局等）"})
            except Exception as e:
                return jsonify({"ok": False, "err": str(e)})
        # regen：据最新企划重生(锁定则拒绝)
        if os.path.exists(lock):
            return jsonify({"ok": False, "err": "大纲已锁定🔒，先解锁再重新生成"})
        try:
            md = cmd_synopsis(_api_args(dir=ROOT))
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        if md:
            return jsonify({"ok": True, "exists": True, "md": md, "locked": False})
        return jsonify({"ok": False, "err": "生成失败（检查 LLM key / 是否有企划）"})

    @app.route("/api/details", methods=["GET", "POST"])
    def api_details():
        p = os.path.join(ROOT, ".nv", "details.md")
        lock = os.path.join(ROOT, ".nv", "details.lock")
        if request.method == "GET":
            if os.path.exists(p):
                return jsonify({"ok": True, "exists": True, "md": open(p, encoding="utf-8").read(), "locked": os.path.exists(lock)})
            return jsonify({"ok": True, "exists": False, "locked": os.path.exists(lock)})
        d = request.get_json(force=True) or {}
        act = d.get("action", "regen")
        if act == "lock":
            open(lock, "w").write("1"); return jsonify({"ok": True, "locked": True})
        if act == "unlock":
            if os.path.exists(lock):
                os.remove(lock)
            return jsonify({"ok": True, "locked": False})
        if act == "save":
            _snap("改详情", [p])
            open(p, "w", encoding="utf-8").write((d.get("md", "") or "").strip() + "\n")
            return jsonify({"ok": True, "md": open(p, encoding="utf-8").read(), "locked": os.path.exists(lock)})
        if os.path.exists(lock):
            return jsonify({"ok": False, "err": "详情已锁定🔒，先解锁再重新生成"})
        try:
            md = cmd_details(_api_args(dir=ROOT))
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        if md:
            return jsonify({"ok": True, "exists": True, "md": md, "locked": False})
        return jsonify({"ok": False, "err": "生成失败（检查 LLM key / 是否有企划）"})

    @app.route("/api/polish", methods=["POST"])
    def api_polish():
        import argparse as _ap
        d = request.get_json(force=True) or {}
        a = _ap.Namespace(dir="", planner="", writer="", deslop=bool(d.get("deslop")), fix=False, max=8)
        try:
            rep = cmd_polish(a) or {}
        except Exception as e:
            return jsonify({"ok": False, "err": str(e)})
        if rep:
            return jsonify({"ok": True, "rep": rep, "deslopped": bool(d.get("deslop"))})
        return jsonify({"ok": False, "err": "复检无结果（检查 LLM key / 是否有场景）"})

    @app.route("/api/applyadvice", methods=["POST"])
    def api_applyadvice():
        d = request.get_json(force=True)
        sid, advice = d.get("scene", ""), d.get("advice", "")
        bible, specs, _ = _specs_from_bible()
        if specs is None:
            return jsonify({"ok": False, "err": "无企划蓝图"})
        spec = next((s for s in specs if s["id"] == sid), None)
        if not spec:
            return jsonify({"ok": False, "err": f"蓝图里没有 {sid}（手加的场景请手动改）"})
        gname, gtext, _, _ = _load_presets(GAMETYPE_GENRE.get(bible.get("_meta", {}).get("gametype", "galgame恋爱"), "galgame视觉小说"))
        sname, settext = load_setting(bible.get("_meta", {}).get("setting", DEFAULT_SETTING))
        cfg = nvlib.load_keys()
        wc, wm = nvlib.client_for(cfg, args.writer or nvlib.conf("models", "writer", "deepseek"))
        same = sorted([x for x in specs if x["route"] == spec["route"]], key=lambda x: x["id"])
        idx = [x["id"] for x in same].index(sid)
        prev_sum = same[idx - 1]["summary"] if idx > 0 else ""
        next_sum = same[idx + 1]["summary"] if idx < len(same) - 1 else ""
        body = gen_body(spec, bible, prev_sum, next_sum, (wc, wm, ""), gtext, settext, sname,
                        dial="严格按以下剧作建议改写本场：" + advice[:1500])
        p = find_scene_path(sid) or new_scene_path(sid, spec["title"])
        _snap("按建议重写 " + sid, [p])
        _backup_write(p, assemble_scene(spec, body))
        return jsonify({"ok": True, "raw": open(p, encoding="utf-8").read()})

    @app.route("/api/audit")
    def api_audit():
        scenes, ids, routes = scan()
        if not scenes:
            return jsonify({"ok": False, "err": "无场景"})
        biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
        bible = json.load(open(biblep, encoding="utf-8")) if os.path.exists(biblep) else {}
        cfg = nvlib.load_keys()
        prov = args.writer or nvlib.conf("models", "reporter", "openai") if cfg.get("OPENAI_API_KEY") else "deepseek"
        cc, mm = nvlib.client_for(cfg, prov)
        gt = bible.get("_meta", {}).get("gametype", "galgame恋爱")
        outline = []
        for r in routes:
            rs = sorted([s for s in scenes if s["route"] == r], key=lambda x: x["id"])
            for s in rs:
                txt = " ".join(line_to_text(ln) for ln in s["lines"] if ln["t"] in ("say", "narr"))
                outline.append(f"[{s['id']} {s['title']}] {txt[:160]}")
        body = "\n".join(outline)[:11000]
        sysp = ("你是资深剧本监制，做**整本一致性审计**。读全剧情梗概，按维度给报告(每条带场景ID)："
                "①伏笔/钩子是否回收 ②线索/因果是否闭环、有无矛盾 ③人物性格/称呼/设定是否前后一致(漂移) "
                "④节奏：是否太平或某段塞太满 ⑤各结局是否都被铺垫得当。最后给【最该先改的5处】。锋利、具体、全中文。")
        rep = nvlib.chat(cc, mm, sysp, f"类型：{gt}。全剧情梗概(按场)：\n{body}\n\n出整本一致性审计报告。", temperature=0.4)
        return jsonify({"ok": True, "report": rep})

    @app.route("/api/trash")
    def api_trash():
        _, base = _vn_projects()
        trash = os.path.join(base, ".trash")
        projs = []
        if os.path.isdir(trash):
            for n in sorted(os.listdir(trash)):
                if os.path.isdir(os.path.join(trash, n)):
                    projs.append(n)
        bdir = os.path.join(SCRIPT_DIR, ".backup")
        scenes_bak = []
        if os.path.isdir(bdir):
            for n in sorted(os.listdir(bdir)):
                if n.endswith(".del.bak"):
                    rel = n[:-8]  # 去掉 .del.bak
                    orig = rel.replace("_", "/", 1)  # 第一个 _ 还原为路线分隔
                    scenes_bak.append({"bak": n, "orig": orig})
        return jsonify({"projects": projs, "scenes": scenes_bak, "trashRel": ".trash", "base": base})

    @app.route("/api/restore", methods=["POST"])
    def api_restore():
        import shutil
        d = request.get_json(force=True)
        kind = d.get("kind", "")
        if kind == "project":
            _, base = _vn_projects()
            src = os.path.join(base, ".trash", d.get("name", ""))
            dest = os.path.join(base, d.get("name", ""))
            if not os.path.isdir(src):
                return jsonify({"ok": False, "err": "回收站里找不到"})
            if os.path.exists(dest):
                return jsonify({"ok": False, "err": "工作区已存在同名项目"})
            shutil.move(src, dest)
            return jsonify({"ok": True})
        if kind == "scene":
            bak = os.path.join(SCRIPT_DIR, ".backup", d.get("bak", ""))
            orig = d.get("orig", "")
            if not os.path.exists(bak) or "/" not in orig:
                return jsonify({"ok": False, "err": "备份或目标无效"})
            route, fn = orig.split("/", 1)
            dest = os.path.join(SCRIPT_DIR, route, fn)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(bak, dest)
            return jsonify({"ok": True, "id": route + "/" + re.split(r"[-—]", fn, 1)[0]})
        return jsonify({"ok": False, "err": "未知类型"})

    # 部署支持：VN_HOST/PORT 环境变量优先（Railway 等平台注入 $PORT，需绑 0.0.0.0）；
    # 本地不设环境变量时退回原默认值，行为不变。
    host = os.environ.get("VN_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT") or args.port)
    print(f"# VN 剧本工作室 ——《{title}》")
    print(f"  打开浏览器： http://{host}:{port}")
    print(f"  项目：{ROOT}")
    print("  左侧选场景 → 中间编辑保存(写回 .md，自动备份) → 右侧 预览/全流程/校验。Ctrl+C 关。")
    app.run(host=host, port=port, debug=False)


def scene_body_text(s):
    """场景里真正的'戏'(对白+旁白)文本，排除指令/选择/跳转/fx。"""
    out = []
    for ln in s["lines"]:
        if ln["t"] == "say":
            out.append(ln.get("text", ""))
        elif ln["t"] == "narr":
            out.append(ln.get("text", ""))
    return "".join(out)


def scene_is_weak(s):
    """启发式判断'弱场/待精修'：占位/太短/没对白/没演出。"""
    body = scene_body_text(s)
    if "此场待写" in body or "待写" in body:
        return True
    says = sum(1 for ln in s["lines"] if ln["t"] == "say")
    has_bg = any(ln["t"] == "dir" and ln.get("key", "").lower() == "bg" for ln in s["lines"])
    if len(body) < 120:
        return True
    if says < 2 and not s.get("is_end"):
        return True
    if not has_bg:
        return True
    return False


def status_data():
    """驾驶舱数据（CLI 与 studio 共用）。"""
    biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
    have_bible = os.path.exists(biblep)
    scenes, ids, routes = scan()
    title = book_title()
    bible = json.load(open(biblep, encoding="utf-8")) if have_bible else {}
    setting = bible.get("_meta", {}).get("setting", "") if have_bible else ""
    d = {"title": title, "have_bible": have_bible, "setting": setting,
         "scenes": len(scenes), "routes": len(routes),
         "crit": 0, "maj": 0, "minor": 0, "weak": [], "exported": False, "next": "", "tip": ""}
    if not have_bible and not scenes:
        d["next"] = "① 出企划蓝图（可审可换版）：nv vn gen --premise \"一句话\" --setting 现代都市 --heroines A,B --plan-only"
        d["tip"] = "先有蓝图，确认后再生成正文——省钱也省心。"
    elif have_bible and not scenes:
        d["next"] = "② 蓝图满意就落地正文：nv vn gen --from-bible（想换版 --regen-plan --plan-only）"
        d["tip"] = "在『企划』标签里可以先改蓝图(女主/秘密/転/结局)，再生成。"
    else:
        issues = check()
        d["crit"] = sum(1 for i in issues if i["severity"] == "critical")
        d["maj"] = sum(1 for i in issues if i["severity"] == "major")
        d["minor"] = sum(1 for i in issues if i["severity"] == "minor")
        d["weak"] = [s["id"] for s in scenes if scene_is_weak(s)]
        d["exported"] = os.path.isdir(os.path.join(ROOT, f"{title}剧本"))
        if d["crit"] or d["maj"]:
            d["next"] = f"③ 先修结构硬错：看『校验』标签（{d['crit']}🔴/{d['maj']}🟠）"
            d["tip"] = "结构硬错（悬空跳转/孤儿/结局不可达）会让流程断，先修。"
        elif d["weak"]:
            d["next"] = f"④ 精修弱场（{len(d['weak'])} 场）：『顾问』看建议 → 选中场『↻重写』可调档/出多版"
            d["tip"] = "弱场=太短/没对白/没演出；先读顾问建议再改，效率高。"
        else:
            d["next"] = "⑤ 通读全流程(点着走) + 『顾问』手艺体检 + 导出 txt/web"
            d["tip"] = "结构与基本质量都过了，重点打磨情感与声口。"
    return d


def cmd_status(args):
    """写作驾驶舱：你在哪一步 + 下一步建议（advisory）。"""
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    d = status_data()
    print(f"# VN 驾驶舱 ——《{d['title']}》　{ROOT}\n")
    print(f"  企划蓝图：{'✅ 有' + ('（背景 '+d['setting']+'）' if d['setting'] else '') if d['have_bible'] else '— 无'}")
    print(f"  场景：{d['scenes']} 场 / {d['routes']} 路线")
    if d["scenes"]:
        vmsg = "✅ 完整" if not (d["crit"] or d["maj"]) else f"⚠ {d['crit']}🔴 / {d['maj']}🟠"
        print(f"  DAG 校验：{vmsg}")
        print(f"  待精修(弱场)：{len(d['weak'])}" + (f"（如 {d['weak'][:6]}）" if d["weak"] else "　✅"))
        print(f"  已导出：{'✅' if d['exported'] else '— 未导出'}")
    print(f"\n→ 下一步：{d['next']}")
    if d["tip"]:
        print(f"  提示：{d['tip']}")
    print("  全部命令：gen(--plan-only/--from-bible) ｜ serve ｜ doctor ｜ graph ｜ validate ｜ route ｜ export ｜ settings")


# ---------------- 剧作顾问（LLM·只建议不改）----------------
DOCTOR_SYS = (
    "你是极严格的 galgame/影视剧作指导，融合 McKee《故事》与日式 galgame 手艺。"
    "**只给可执行的修改建议，绝不替作者改写正文。**针对给定的一条线(按场顺序)逐场诊断，四个维度：\n"
    "① 场景是否'转'：本场'我'与她的关系值有无可感变化？只交代信息而关系不变=废场，要点名。\n"
    "② 転/反转冲击力：该揭的秘密揭了吗？有没有'重新解释前文'的回马枪？冲击够不够、是否突兀。\n"
    "③ 声口差异化：女主说话是否可辨识、有没有串味；主角第一人称内心是否一致、不 OOC。\n"
    "④ 节奏与选择质量：详略/强度是否随节拍递进(别太平)；分支选择是否真有分量(而非白给/陷阱)。\n"
    "输出：先逐场给【场景ID】+ 最关键的 1-2 条改法(具体、能落地)；最后给【整线总评】+【最该先改的3处】。"
    "简洁、锋利、不客套，全程简体中文。")


def cmd_doctor(args):
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    scenes, ids, routes = scan()
    if not scenes:
        print("剧本/ 下还没有场景。先 nv vn gen。"); return
    biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
    bible = json.load(open(biblep, encoding="utf-8")) if os.path.exists(biblep) else {}
    hmap = {h.get("name"): h for h in bible.get("heroines", [])}
    cfg = nvlib.load_keys()
    prov = args.model or nvlib.conf("models", "auditor", "deepseek")
    cc, mm = nvlib.client_for(cfg, prov)

    # 选范围：--scene 单场 / --route 单线 / 默认全部按路线
    if args.scene:
        groups = {args.scene.split("/")[0]: [s for s in scenes if s["id"] == args.scene]}
    elif args.route:
        rt = args.route if args.route.endswith("线") or args.route in (COMMON_ROUTE, ENDING_ROUTE) else args.route + "线"
        groups = {rt: [s for s in scenes if s["route"] == rt]}
    else:
        groups = {}
        for s in scenes:
            groups.setdefault(s["route"], []).append(s)
    groups = {k: v for k, v in groups.items() if v}
    ntgt = sum(len(v) for v in groups.values())
    print(f"# 剧作顾问（{prov}·只建议不改）　范围：{', '.join(groups)}　{ntgt} 场\n")

    def critique(route, ss):
        ss = sorted(ss, key=lambda x: x["id"])
        h = route[:-1] if route.endswith("线") else None
        hero = hmap.get(h, {})
        ctx = ""
        if hero:
            ctx = (f"\n【这条线女主】{h}：{hero.get('archetype','')}｜内核 {hero.get('core','')}｜"
                   f"秘密 {hero.get('secret','')}｜该线転(真相) {hero.get('turn','')}")
        body = "\n\n".join(f"== {s['id']} 〔{s['title']}〕 戏份:{s.get('fm',{}).get('戏份','')} ==\n" +
                           "\n".join(line_to_text(ln) for ln in s["lines"] if line_to_text(ln)) for s in ss)
        user = (f"路线【{route}】，按场顺序如下{ctx}\n\n{body[:9000]}\n\n按四维诊断并给可落地改法。")
        return route, nvlib.chat(cc, mm, DOCTOR_SYS, user, temperature=0.4)

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(critique, r, ss) for r, ss in groups.items()]
        for f in as_completed(futs):
            route, rep = f.result()
            print(f"\n{'='*8} {route} {'='*8}\n{rep}\n")
    print("→ 据建议重写：nv vn gen --scene <id> [--dial 更甜/更虐/更短] ｜ 或 nv vn serve 里手改/一键重写")


def cmd_repcheck(args):
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    scenes, _, _ = scan()
    if not scenes:
        print("剧本/ 下没有场景。"); return
    r = repcheck_report(scenes)
    print(f"# 重复/同质检测（{len(scenes)} 场）\n")
    print("· 被用滥的 4 字片段：" + ("、".join(f"{p}×{n}" for p, n in r["phrases"]) or "—"))
    print("· 身体动作口头禅：" + ("、".join(f"{w}×{n}" for w, n in r["actions"]) or "—"))
    print("· 重复场景地点：" + ("、".join(f"{k}×{n}" for k, n in r["bgdup"]) or "—"))
    print("\n→ 一键润色去重：nv vn deslop [--max N]（或工作室「诊断修复」里点）")


def cmd_deslop(args):
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    scenes, _, _ = scan()
    if not scenes:
        print("剧本/ 下没有场景。"); return
    print(f"◆ 润色去重（重复最多的 {args.max} 场，writer={args.writer or nvlib.conf('models','writer','deepseek')}）…")
    res = run_deslop(scenes, args.writer or "", args.max)
    print(f"   ✓ 已改写 {res['changed']} 场：{res['touched']}")
    if res["avoid"]:
        print(f"   针对的高频表达：{'、'.join(res['avoid'])}")


POLISH_SYS = ("你是资深剧本统筹/终审。给你一部互动剧本的全场缩略与伏笔规划，请站在**全局**做终审，"
              "只输出 JSON：找跨场矛盾、核对伏笔埋收、点出最该润色的场。客观、具体、可执行。")
POLISH_SCHEMA = (
    '{'
    '"contradictions":[{"where":"涉及场景id(可多个,逗号分隔)","issue":"具体的跨场矛盾(信物/称呼/时间线/已成事实/人物认知)","fix":"怎么改"}],'
    '"foreshadows":[{"id":"伏笔id","status":"ok/未埋/未回收/早泄","note":"落实情况与缺口建议"}],'
    '"pacing":"整体节奏与戏剧性一句点评(哪里太平/哪里草草)",'
    '"polish_targets":["最该润色或最平淡的场景id(3~6个)"]'
    '}')


def cmd_polish(args):
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    scenes, ids, routes = scan()
    if not scenes:
        print("剧本/ 下没有场景。"); return
    biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
    bible = json.load(open(biblep, encoding="utf-8")) if os.path.exists(biblep) else {}
    outline = bible.get("_outline", {}) or {}
    fs = outline.get("foreshadows", [])
    cfg = nvlib.load_keys()
    pc, pm = nvlib.client_for(cfg, args.planner or nvlib.conf("models", "reporter", "openai"))
    view = []
    for s in sorted(scenes, key=lambda x: (x["route"], x["tok"])):
        body = " ".join(ln.get("text", "") for ln in s["lines"] if ln["t"] in ("say", "narr"))
        view.append(f"{s['id']}〔{s['title']}〕：{body[:130]}")
    fstext = "\n".join(f"- {f.get('id')}:{f.get('what','')}（计划 埋{f.get('plant')}→收{f.get('payoff')}）" for f in fs) or "（无伏笔规划）"
    print(f"◆ 层4 全局复检（统筹终审，planner={args.planner or nvlib.conf('models','reporter','openai')}，{len(scenes)} 场）…")
    user = ("【全部场景缩略(按线/序)】\n" + "\n".join(view) +
            "\n\n【伏笔规划表(应被正文落实)】\n" + fstext +
            "\n\n请全局终审：①找出**跨场矛盾**(同一信物/称呼/时间线/已成事实/人物认知前后不一)；"
            "②核对每条伏笔是否真在 plant 场埋了、payoff 场收了(status：ok/未埋/未回收/早泄)；"
            "③点评整体节奏与戏剧性、列出最该润色或最平的场。\n严格输出 JSON：\n" + POLISH_SCHEMA)
    raw = nvlib.chat(pc, pm, POLISH_SYS, user, temperature=0.4)
    rep = nvlib.extract_json(raw, kind="object") or {}
    cons = rep.get("contradictions", []) or []
    fos = rep.get("foreshadows", []) or []
    print(f"\n■ 跨场矛盾（{len(cons)}）")
    for c in cons:
        print(f"  🔺 [{c.get('where','')}] {c.get('issue','')}\n      改：{c.get('fix','')}")
    bad_fo = [f for f in fos if f.get("status") and f.get("status") != "ok"]
    print(f"\n■ 伏笔落实（问题 {len(bad_fo)}/{len(fos)}）")
    for f in bad_fo:
        print(f"  ⚠ {f.get('id','')}：{f.get('status','')} — {f.get('note','')}")
    print(f"\n■ 节奏/戏剧性：{rep.get('pacing','')}")
    if rep.get("polish_targets"):
        print(f"■ 最该润色：{'、'.join(rep['polish_targets'])}")
    # 落报告
    rdir = nvlib.ppath("审稿记录"); os.makedirs(rdir, exist_ok=True)
    repp = os.path.join(rdir, "vn_全局复检.md")
    with open(repp, "w", encoding="utf-8") as fp:
        fp.write(f"# VN 全局复检（层4）\n\n## 跨场矛盾\n")
        for c in cons:
            fp.write(f"- **[{c.get('where','')}]** {c.get('issue','')}\n  - 改：{c.get('fix','')}\n")
        fp.write("\n## 伏笔落实\n")
        for f in fos:
            fp.write(f"- {f.get('id','')}（{f.get('status','')}）：{f.get('note','')}\n")
        fp.write(f"\n## 节奏/戏剧性\n{rep.get('pacing','')}\n\n## 最该润色\n{'、'.join(rep.get('polish_targets',[]))}\n")
    print(f"\n   报告 → {os.path.relpath(repp, ROOT)}")
    # 润色（安全改写：去重，opt-in）
    if getattr(args, "deslop", False) or getattr(args, "fix", False):
        print(f"\n◆ 文笔润色去重（writer={args.writer or nvlib.conf('models','writer','deepseek')}）…")
        res = run_deslop(scenes, args.writer or "", getattr(args, "max", 8) or 8)
        print(f"   ✓ 已改写 {res['changed']} 场：{res['touched']}")
    else:
        print("   （矛盾/伏笔为提案，按建议在工作室单场重写；加 --deslop 顺带润色去重）")
    return rep


SYNOPSIS_SYS = ("你是顶尖剧本编辑/故事顾问。为一部互动剧本写一份**故事大纲**——**不是干巴巴的缩写**，"
                "而是要写出戏剧张力、清晰的故事结构、点出最精彩的转折与最痛的刀，让人读了就想玩。"
                "语言凝练有力、画面感强；忠于素材里的人物/信物/真相，别瞎编。只输出中文 markdown。")


def _synopsis_material(bible):
    """纯基于企划(bible)的素材——不依赖正文，故企划一出即可生成大纲(先行·宏观指导)。"""
    m = bible.get("_meta", {})
    out = [f"类型：{m.get('gametype','')}　背景：{m.get('setting','')}　篇幅：{m.get('length','')}",
           f"概念：{bible.get('concept','')}", f"主题：{bible.get('theme','')}", f"舞台：{bible.get('stage','')}"]
    p = bible.get("protagonist", {})
    out.append(f"主角：{p.get('name','')}——{p.get('desc','')}")
    for h in bible.get("heroines", []):
        ks = h.get("keepsake") or {}
        ks = ks.get("item", "") if isinstance(ks, dict) else str(ks)
        out.append(f"【{h.get('name','')}·{h.get('archetype','')}】内核:{h.get('core','')}｜创伤:{h.get('wound','')}｜信物:{ks}"
                   f"｜共通线钩子:{h.get('setup','')}｜转折真相:{h.get('turn','')}｜催泪刀:{h.get('knife','')}"
                   f"｜TrueEnd:{h.get('true_end','')}｜GoodEnd:{h.get('good_end','')}")
    for c in bible.get("supporting", []):
        if c.get("name"):
            out.append(f"配角：{c.get('name','')}（{c.get('role','')}）{c.get('desc','')}")
    for r in (bible.get("relations") or [])[:10]:
        w = r.get("who", [])
        if len(w) >= 2:
            out.append(f"关系：{w[0]}↔{w[1]} {r.get('type','')}（{r.get('note','')}）")
    out.append("结局走向：")
    for h in bible.get("heroines", []):
        out.append(f"  {h.get('name','')}：True={h.get('true_end','')}｜Good={h.get('good_end','')}")
    bad = next((h.get("bad_share") for h in bible.get("heroines", []) if h.get("bad_share")), "")
    if bad:
        out.append(f"  通用Bad：{bad}")
    return "\n".join(out)


def _gen_synopsis(bible, pcli):
    """据企划写一份有戏剧张力的故事大纲 markdown(宏观)。返回 md 字符串(失败返回'')。"""
    pc, pm, _ = pcli
    title = bible.get("_meta", {}).get("title", "本作")
    mat = _synopsis_material(bible)
    user = (f"为《{title}》写故事大纲。企划素材：\n{mat[:6500]}\n\n"
            "严格按下面结构输出 markdown，要有戏剧张力、点出最精彩的转折与痛点，**不是平淡缩写**：\n"
            f"# 《{title}》故事大纲\n> 一句话 logline（最抓人的钩子）\n\n"
            "## 故事梗概\n（2-3 段：主角处境与世界 → 核心冲突/悬念/钩子 → 整体走向与主题；写出张力与画面感，别剧透到索然无味）\n\n"
            "## 故事结构\n（共通线如何把人物铺到一起、推向分歧点；分歧点上玩家在什么之间抉择）\n\n"
            "## 各线与高潮\n（每条线一小节：`### 名字线` + 一句定位 + 脉络一两句 + **转折(最痛或最炸的那一下)** + 高潮）\n\n"
            "## 多结局\n（每个结局一条：怎么走到 + 结局是什么 + 情感落点；True / Good / Bad 都要列清）")
    md = nvlib.chat(pc, pm, SYNOPSIS_SYS, user, temperature=0.6)
    return md.strip() if (md and not md.startswith("__ERROR__")) else ""


def cmd_synopsis(args):
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
    if not os.path.exists(biblep):
        print("还没有企划蓝图，先生成剧本。"); return None
    bible = json.load(open(biblep, encoding="utf-8"))
    cfg = nvlib.load_keys()
    pn = getattr(args, "planner", "") or nvlib.conf("models", "reporter", "openai")
    pc, pm = nvlib.client_for(cfg, pn)
    print(f"◆ 撰写《{bible.get('_meta',{}).get('title','本作')}》故事大纲（基于企划·planner={pn}）…")
    md = _gen_synopsis(bible, (pc, pm, pn))
    if not md:
        print("生成失败（检查 LLM key / 网络）。"); return None
    outp = os.path.join(ROOT, ".nv", "synopsis.md")
    open(outp, "w", encoding="utf-8").write(md + "\n")
    print("\n" + md)
    print(f"\n→ 已存 {os.path.relpath(outp, ROOT)}（工作室「企划→大纲」可看/重生）")
    return md


DETAILS_SYS = ("你是世界设定主笔。基于企划与故事大纲，把其中**重要的事件、特殊的事物/道具/技术、需要解释的角色、组织/势力**"
               "逐一展开成清晰的设定词条——交代来历、规则或运作方式、意义、与主线人物的关系，供写正文时统一参照、不跑偏。"
               "只挑真正重要、需要展开的（6-14 条），别把路人都列；忠于企划与大纲、别瞎编。只输出中文 markdown。")


def _gen_details(bible, synopsis_md, pcli):
    """据企划+大纲把关键事件/事物/角色/组织扩写成设定词条 markdown。返回 md(失败返回'')。"""
    pc, pm, _ = pcli
    mat = _synopsis_material(bible)
    user = (f"【企划素材】\n{mat[:4200]}\n\n【故事大纲】\n{(synopsis_md or '')[:3000]}\n\n"
            "把上面提到的**重要事件 / 特殊事物·道具·技术 / 需要解释的角色 / 组织·势力**挑出来，逐条写设定词条。"
            "用 markdown，每条格式：\n## 词条名（类别：角色/组织/事件/事物/概念/技术）\n一句定位。\n详细设定(来历、规则或运作、意义、与主线/人物的关系)。\n\n"
            "条目按 角色→组织→事物/技术→事件 大致归类排列。")
    md = nvlib.chat(pc, pm, DETAILS_SYS, user, temperature=0.6)
    return md.strip() if (md and not md.startswith("__ERROR__")) else ""


def cmd_details(args):
    base = getattr(args, "dir", "") or ROOT
    _ensure_proj(base)
    biblep = os.path.join(ROOT, ".nv", "vn_bible.json")
    if not os.path.exists(biblep):
        print("还没有企划蓝图，先生成剧本。"); return None
    bible = json.load(open(biblep, encoding="utf-8"))
    synp = os.path.join(ROOT, ".nv", "synopsis.md")
    syn_md = open(synp, encoding="utf-8").read() if os.path.exists(synp) else ""
    cfg = nvlib.load_keys()
    pn = getattr(args, "planner", "") or nvlib.conf("models", "reporter", "openai")
    pc, pm = nvlib.client_for(cfg, pn)
    print(f"◆ 撰写《{bible.get('_meta',{}).get('title','本作')}》设定详情（基于企划+大纲·planner={pn}）…")
    md = _gen_details(bible, syn_md, (pc, pm, pn))
    if not md:
        print("生成失败（检查 LLM key / 网络）。"); return None
    outp = os.path.join(ROOT, ".nv", "details.md")
    open(outp, "w", encoding="utf-8").write(md + "\n")
    print("\n" + md)
    print(f"\n→ 已存 {os.path.relpath(outp, ROOT)}（工作室「企划→大纲→详情」可看/重生；写正文将据此统一设定）")
    return md


def cmd_merge(args):
    ws = os.path.dirname(nvlib.project())   # 工作区根（各书的并列父目录）
    def _resolve(s):
        return s if os.path.isabs(s) else (s if os.path.isdir(os.path.join(s, "剧本")) else os.path.join(ws, s))
    srcs = [os.path.abspath(_resolve(s)) for s in (args.projects or []) if s.strip()]
    srcs = [s for s in srcs if os.path.isdir(os.path.join(s, "剧本"))]
    if len(srcs) < 2:
        print("至少要给 2 个含 剧本/ 的项目目录。"); return
    title = args.title or "拼接长剧本"
    into = args.into or title
    into = into if os.path.isabs(into) else os.path.join(ws, into)
    print(f"◆ 拼接 {len(srcs)} 个项目 → {into}")
    for i, s in enumerate(srcs, 1):
        print(f"   卷{i}　{os.path.basename(s.rstrip('/'))}")
    total = merge_projects(srcs, into, title)
    print(f"   ✓ 共写出 {total} 场 → {os.path.join(into, '剧本')}")
    print(f"   切过去写：bash 工具/nv vn serve  （或 nv use {into}）")


def cmd_types(_):
    print(f"# 游戏类型（{len(GAMETYPES)} 种）　— gen 时用 --gametype <名>\n")
    for k, v in GAMETYPES.items():
        star = "（默认）" if k == "galgame恋爱" else ""
        print(f"- **{k}**{star}　{v}")
    print("\n类型=玩法形式，与 --setting 世界背景正交（如 侦探推理 × 仙侠背景）。")
    print("例：nv vn gen --premise \"暴雪山庄连环命案\" --gametype 侦探推理 --setting 现代都市 --common 2 --per-route 5 --plan-only")
    print("（引擎/校验/工作室/试玩/导出 全类型通用；更多类型可按需扩。）")


def cmd_settings(_):
    ss = available_settings()
    if not ss:
        print(f"未找到背景层目录 {SETTINGS_DIR}"); return
    print(f"# galgame 世界背景层（{len(ss)} 个）　— gen 时用 --setting <名>\n")
    for s in ss:
        _, txt = load_setting(s)
        desc = ""
        for line in txt.splitlines():
            m = re.search(r"世界底色：(.+)", line)
            if m:
                desc = m.group(1).strip(); break
        star = "（默认）" if s == DEFAULT_SETTING else ""
        print(f"- **{s}**{star}　{desc[:46]}")
    print("\n例：nv vn gen --premise \"…\" --setting 仙侠 --heroines 师姐,小师妹")
    print("新增背景：在 工具/gal背景/ 下加 <名>.md（含『世界底色/语域/意象/女主原型/心动场景本地化』）即可被识别。")


STUDIO_HTML = r"""<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>__TITLE__ · 剧本工作室</title>
<link rel="icon" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMiAzMiI+PHJlY3Qgd2lkdGg9IjMyIiBoZWlnaHQ9IjMyIiByeD0iNyIgZmlsbD0iIzdiNWVhNyIvPjxnIHN0cm9rZT0iI2ZmZiIgc3Ryb2tlLXdpZHRoPSIyLjQiIHN0cm9rZS1saW5lY2FwPSJyb3VuZCI+PHBhdGggZD0iTTEwIDE2TDIwLjUgOSIvPjxwYXRoIGQ9Ik0xMCAxNkwyMC41IDIzIi8+PC9nPjxnIGZpbGw9IiNmZmYiPjxjaXJjbGUgY3g9IjgiIGN5PSIxNiIgcj0iMy4yIi8+PGNpcmNsZSBjeD0iMjIiIGN5PSI4IiByPSIzLjIiLz48Y2lyY2xlIGN4PSIyMiIgY3k9IjI0IiByPSIzLjIiLz48L2c+PC9zdmc+">
<style>
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 system-ui,"Microsoft YaHei",sans-serif;background:#f4f2ee;color:#222;height:100vh;display:flex;flex-direction:column}
@media(prefers-color-scheme:dark){body{background:#1b1b1f;color:#e6e6e6}}
header{background:#7b5ea7;color:#fff;padding:4px 12px;display:flex;gap:10px;align-items:center;flex:none}
header b{font-size:15px}.muted{opacity:.8;font-size:12px}
#nextbar{background:#efe9f6;color:#5a3f86;padding:3px 12px;font-size:12px;border-bottom:1px solid #0001;flex:none}
@media(prefers-color-scheme:dark){#nextbar{background:#2a2438;color:#c9b8e6}}
select{font:inherit;padding:5px 6px;border-radius:6px;border:1px solid #0002;background:transparent;color:inherit}
.cheat{font-size:13px;line-height:1.9}.cheat code{background:#0001;padding:1px 5px;border-radius:4px}
.vcard{border:1px solid #7b5ea7;border-radius:8px;padding:10px;margin:8px 0}
.vcard pre{white-space:pre-wrap;font:13px/1.6 ui-monospace,monospace;max-height:220px;overflow:auto;margin:6px 0}
main{flex:1;display:flex;min-height:0}
#side{width:195px;flex:none;border-right:1px solid #0002;overflow:auto;padding:5px;font-size:12.5px}
#side h4{margin:7px 4px 2px;color:#7b5ea7;display:flex;justify-content:space-between}
#side a{display:block;padding:2px 6px;border-radius:5px;color:inherit;text-decoration:none;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#side a:hover{background:#7b5ea733}#side a.sel{background:#7b5ea7;color:#fff}#side a.end{color:#c0392b}
#side h4{align-items:center;gap:4px}#side h4 span{flex:1;min-width:0;white-space:nowrap}
.sgen{flex:none;font-size:10px;padding:1px 6px;background:#7b5ea7;color:#fff;border:0;border-radius:5px;cursor:pointer}
.sgen:hover{background:#6a4f96}
#mid{flex:1;display:flex;flex-direction:column;min-width:0;border-right:1px solid #0002}
#mtop{padding:4px 8px;display:flex;gap:6px;align-items:center;border-bottom:1px solid #0002;flex-wrap:wrap}
#ed{flex:1;width:100%;border:0;padding:8px 12px;font:13px/1.55 ui-monospace,Consolas,monospace;resize:none;background:transparent;color:inherit}
#live{flex:1;overflow:auto;padding:8px 12px}
.livestatus{font-size:12px;color:#7b5ea7;margin-bottom:6px;display:flex;gap:12px;flex-wrap:wrap}
.lsay{margin:5px 0;padding:5px 10px;background:#7b5ea715;border-radius:9px;border-left:3px solid #7b5ea7}.lsay b{color:#7b5ea7}
.lnarr{margin:5px 0;padding:2px 6px;color:inherit;opacity:.78;font-style:italic;border-left:2px solid #0002}
.led{outline:none;border-radius:4px;padding:0 3px;cursor:text;transition:background .12s}
.led:hover{background:#7b5ea714}.led:focus{background:#7b5ea722;box-shadow:0 0 0 1px #7b5ea766}
.lsay .nm{color:#7b5ea7;font-weight:700}.lsay .emo{color:#999;font-size:.9em}
.opt2{margin:4px 0;display:flex;align-items:baseline;gap:6px}.opt2 .led{flex:1}
.gotolink{font-size:12px;color:#2980b9;cursor:pointer;white-space:nowrap}.gotolink:hover{text-decoration:underline}
.ldir{font-size:12px;color:#999;margin:4px 0}
.lchoice{margin:10px 0;display:flex;flex-direction:column;gap:5px}
.lchoice .opt{text-align:left;background:#7b5ea7;color:#fff;border-radius:7px;padding:7px 10px}
.lcond{color:#2980b9;font-size:13px;margin:6px 0}.lcond a{cursor:pointer;text-decoration:underline}
.lnext{margin:12px 0}.lnext button{padding:8px 16px}
.lend{margin:12px 0;padding:10px;background:#c0392b22;border-radius:8px;text-align:center;font-weight:700;color:#c0392b}
.acard{border:1px solid #0002;border-radius:8px;padding:6px 8px;margin:4px 0}
#pane .mfield{margin:4px 0}#pane .mfield label{display:block;font-size:11.5px;color:#888;margin-bottom:1px}
#pane .mfield input,#pane .mfield textarea{width:100%;padding:4px 7px;border:1px solid #0002;border-radius:6px;background:transparent;color:inherit;font:inherit}
.diag-ok{padding:10px;background:#27ae6022;border-radius:8px;color:#1e8449}
.diag-bad{padding:10px;background:#c0392b22;border-radius:8px;color:#c0392b;font-weight:700}
button{padding:4px 10px;border:0;border-radius:6px;background:#7b5ea7;color:#fff;cursor:pointer;font:inherit}
button.ghost{background:#0001;color:inherit}button:disabled{opacity:.5;cursor:default}
#right{width:380px;flex:none;display:flex;flex-direction:column}
/* —— iPad 及以上屏幕适配（响应式 + 触屏）—— */
@media (max-width:1180px){#side{width:168px;font-size:12px;padding:4px}#right{width:320px}#pane{font-size:13px;padding:7px 9px}}
@media (max-width:920px){#side{width:144px}#right{width:286px}header{gap:6px;padding:4px 8px}header b{font-size:14px}#wcstat{display:none}#tabs span{padding:7px 8px;font-size:12px}#mtop{padding:4px 6px}}
@media (hover:none){
  .gnode .gx,.gnode .port{display:block}          /* 触屏没 hover：删除/连线端口常显 */
  .led:hover{background:#7b5ea712}
  button,.sgen,#tabs span,#side a,#maptools button{min-height:38px}   /* 触摸目标≥38px */
  .gnode{padding:7px 9px}.gnode .gx{width:22px;height:22px;line-height:22px}.gnode .port{width:18px;height:18px}
  #minimap{width:132px;height:94px}
  #mapcanvas,#map{touch-action:none}              /* 触屏拖拽不被页面滚动抢走 */
}
#tabs{display:flex;border-bottom:1px solid #0002;flex-wrap:wrap}
#tabs span{padding:5px 10px;cursor:pointer;font-size:12.5px}#tabs span.on{border-bottom:2px solid #7b5ea7;color:#7b5ea7;font-weight:700}
#pane{flex:1;overflow:auto;padding:8px 11px;font-size:13.5px}
.dir{color:#888;font-style:italic;font-size:12px;margin:4px 0}
.narr{margin:4px 0;opacity:.92}.say{margin:4px 0;padding:4px 8px;background:#fff8;border-radius:7px}.say b{color:#7b5ea7}
.choice{margin:8px 0;padding:8px;border:1px dashed #7b5ea7;border-radius:8px}
button.opt{display:block;width:100%;text-align:left;margin:4px 0;padding:7px 10px}
.cond{color:#2980b9;font-size:13px;margin:6px 0}
.nx{margin:10px 0}.end{margin:12px 0;padding:10px;background:#c0392b22;border-radius:8px;text-align:center;font-weight:700;color:#c0392b}
.iss{margin:6px 0;padding:7px 9px;border-radius:6px;background:#0001;cursor:pointer;font-size:13px}
.iss.critical{border-left:4px solid #c0392b}.iss.major{border-left:4px solid #e67e22}.iss.minor{border-left:4px solid #f1c40f}
.pill{display:inline-block;background:#7b5ea733;border-radius:9px;padding:1px 7px;margin:0 3px;font-size:12px}
#stat{font-size:12px;opacity:.8}.bc{font-size:11px;color:#888;margin-bottom:6px}
#map{overflow:hidden;height:100%;position:relative;cursor:grab}
#mapcanvas{cursor:grab}
#maptools{position:sticky;top:0;z-index:5;background:var(--mt,#f4f2ee);padding:6px;display:flex;gap:6px;flex-wrap:wrap;border-bottom:1px solid #0001}
@media(prefers-color-scheme:dark){#maptools{background:#23232a}}
#maptools button{padding:5px 9px;font-size:13px}#maptools .hint{font-size:12px;color:#888;align-self:center}
#mapcanvas{position:absolute;left:0;top:0;will-change:transform}
#mapedges{position:absolute;left:0;top:0}
#minimap{position:absolute;right:10px;bottom:10px;z-index:6;background:var(--mt,#f4f2ee);border:1px solid #0002;border-radius:6px;box-shadow:0 1px 6px #0003;cursor:crosshair;opacity:.92}
@media(prefers-color-scheme:dark){#minimap{background:#23232a;border-color:#fff2}}
#mapedges .vis{pointer-events:none}#mapedges .hit{pointer-events:stroke;cursor:pointer}
.gx{position:absolute;top:-8px;right:-8px;width:18px;height:18px;border-radius:50%;background:#c0392b;color:#fff;
 font-size:12px;line-height:18px;text-align:center;display:none;cursor:pointer}
.gnode:hover .gx{display:block}
.gnode .port{position:absolute;right:-8px;top:50%;transform:translateY(-50%);width:14px;height:14px;border-radius:50%;
 background:#7b5ea7;border:2px solid #fff;cursor:crosshair;display:none;z-index:2}
.gnode:hover .port{display:block}
.gnode{position:absolute;width:140px;min-height:38px;box-sizing:border-box;border:1.5px solid #999;border-radius:8px;
 background:#ffffff14;padding:5px 7px;font-size:12px;cursor:grab;user-select:none;backdrop-filter:blur(2px)}
.gnode:active{cursor:grabbing}.gnode.end{border-color:#c0392b;background:#c0392b22}
.gnode.choice{border-color:#7b5ea7;background:#7b5ea722}.gnode.weak{border-style:dashed}
.gnode.sel{box-shadow:0 0 0 3px #7b5ea7aa}.gnode.src{box-shadow:0 0 0 3px #e67e22}
.gnode .t{font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.gnode .i{color:#888;font-size:10px}
.dbg{font-size:12px;background:#0001;border-radius:8px;padding:8px;margin-bottom:8px;line-height:1.9}
.dbg input[type=number]{width:54px}.dbg select{max-width:130px}
.statrow{display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px solid #0001;font-size:13px}
.bal{margin:6px 0;padding:7px 9px;border-radius:6px;background:#0001;font-size:13px}
.bal.ok{border-left:4px solid #27ae60}.bal.warn{border-left:4px solid #e67e22}
.synbar{display:flex;gap:6px;align-items:center;margin-bottom:8px;flex-wrap:wrap}
.synbox{line-height:1.75;font-size:14px;max-width:760px}
.synbox h2{color:#7b5ea7;font-size:19px;margin:6px 0 10px;border-bottom:2px solid #7b5ea733;padding-bottom:4px}
.synbox h3{color:#7b5ea7;font-size:16px;margin:16px 0 6px}.synbox h4{color:#6a4f96;font-size:14px;margin:10px 0 4px}
.synbox blockquote{margin:6px 0;padding:8px 12px;background:#7b5ea712;border-left:3px solid #7b5ea7;border-radius:0 6px 6px 0;font-style:italic}
.synbox ul{margin:6px 0;padding-left:20px}.synbox li{margin:3px 0}.synbox b{color:#c0392b}
.split{flex:none;width:6px;cursor:col-resize;background:#0001}.split:hover{background:#7b5ea780}
#projlist{position:absolute;top:42px;left:10px;z-index:60;background:#23232a;color:#eee;border-radius:8px;padding:6px;min-width:280px;max-height:70vh;overflow:auto;box-shadow:0 6px 24px #0007;display:none}
#projlist a{display:block;padding:6px 9px;border-radius:6px;cursor:pointer;font-size:13px;color:#eee;text-decoration:none}
#projlist a:hover{background:#7b5ea7}#projlist a.cur{background:#7b5ea755;font-weight:700}
#projlist .np{border-top:1px solid #fff2;margin-top:6px;padding-top:8px}
#modal{position:fixed;inset:0;background:rgba(20,18,26,.5);z-index:90;display:none;align-items:center;justify-content:center;padding:20px}
#modalbox{background:#f6f4ef;color:#222;border-radius:12px;padding:18px 20px;min-width:320px;max-width:520px;width:100%;box-shadow:0 12px 44px #0009;max-height:86vh;overflow:auto}
@media(prefers-color-scheme:dark){#modalbox{background:#23232a;color:#e6e6e6}}
#modalbox h3{margin:0 0 8px;color:#7b5ea7;font-size:16px}
#modalbox .mmsg{font-size:14px;line-height:1.7;white-space:pre-wrap;margin-bottom:6px}
#modalbox .mfield{margin:9px 0}#modalbox .mfield label{display:block;font-size:12px;color:#888;margin-bottom:3px}
#modalbox .mfield input,#modalbox .mfield select,#modalbox .mfield textarea{width:100%;padding:7px 9px;border:1px solid #0002;border-radius:7px;background:transparent;color:inherit;font:inherit}
#modalbox .mbtns{display:flex;gap:8px;justify-content:flex-end;margin-top:14px;flex-wrap:wrap}
#modalbox button.danger{background:#c0392b}
#setup{position:fixed;inset:0;background:rgba(20,18,26,.55);z-index:50;display:none;overflow:auto;padding:24px}
#setupbox{max-width:780px;margin:0 auto;background:#f6f4ef;color:#222;border-radius:12px;padding:20px 22px}
@media(prefers-color-scheme:dark){#setupbox{background:#23232a;color:#e6e6e6}}
#setupbox h2{margin:0 0 4px;color:#7b5ea7}#setupbox .row{margin:10px 0}
#setupbox label{display:block;font-size:13px;color:#888;margin-bottom:3px}
#setupbox input,#setupbox select,#setupbox textarea{width:100%;padding:7px 9px;border:1px solid #0002;border-radius:7px;background:transparent;color:inherit;font:inherit}
#setupbox .g3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px}
#setupbox .g2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.pool{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.pool .chip{background:#7b5ea733;border-radius:12px;padding:3px 10px;cursor:pointer;font-size:13px}.pool .chip:hover{background:#7b5ea7;color:#fff}
.rost{width:100%;border-collapse:collapse;font-size:13px}.rost th{color:#888;font-weight:600;text-align:left;padding:3px}
.rost td{padding:2px}.rost input,.rost select{padding:4px 6px}
#adv{display:flex;flex-direction:column;height:100%}
#advstatus{font-size:12px;color:#7b5ea7;padding:5px 2px;border-bottom:1px solid #0001;display:flex;gap:14px;flex-wrap:wrap}
#advscreen{flex:1;overflow:auto;padding:10px 12px;cursor:pointer}
.advlog{opacity:.4;margin:5px 0;font-size:14px}.advnow{margin:10px 0;font-size:16px;line-height:1.7}
.advnow .who,.advlog .who{color:#7b5ea7;font-weight:700}
#advhint{text-align:center;color:#999;font-size:12px;padding:5px;border-top:1px solid #0001}
</style></head><body>
<header><b id="projname">__TITLE__</b>
<button onclick="toggleProjects()" style="background:#fff3;padding:3px 9px;border-radius:6px" title="切换剧本项目">切换▾</button>
<span class="muted">剧本工作室</span>
<span style="margin-left:auto"></span>
<span id="wcstat" class="muted" style="margin-right:12px;cursor:default" title="总字数 / 各线字数 / 预估游戏时长（点击看各线明细）" onclick="alert(window._wcDetail||'')"></span>
<button onclick="doUndo()" id="bundo" style="background:#fff3;padding:5px 10px" title="撤销上一步删除/编辑">↶ 撤销</button>
<button onclick="openSetup(true)" id="bedit" style="background:#fff3;padding:5px 10px" title="改类型/背景/角色等设定，并据此重生成受影响的场">✎ 改设定</button>
<button onclick="openSetup(false)" id="bnew" style="background:#fff3;padding:5px 10px">✨ 新建项目</button>
<button onclick="exportAll()" id="bexp" style="background:#0003;padding:5px 10px">⬇ 导出全部</button>
<div id="projlist"></div></header>
<div id="nextbar">下一步：加载中…</div>
<main>
<div id="side"></div>
<div id="mid">
  <div id="mtop"><b id="curid">（选左侧场景）</b>
    <button onclick="toggleMode()" id="btoggle" title="预览(对话/动作分开·可点走) 与 源码编辑 切换">✎ 编辑</button>
    <button onclick="save()" id="bsave" style="display:none">保存</button>
    <select id="dial" title="重写调档">
      <option value="">原味重写</option><option>更甜</option><option>更虐</option><option>更短</option>
      <option>更长</option><option>换视角</option><option>更含蓄</option><option>更高能</option><option>更日常</option>
    </select>
    <select id="nvar" title="出几个候选挑"><option value="1">1版</option><option value="2">2版挑</option><option value="3">3版挑</option></select>
    <button class="ghost" onclick="regen()" id="bregen" title="用 deepseek 按调档重写本场">↻ 重写</button>
    <span id="stat"></span></div>
  <textarea id="ed" placeholder="← 选左侧场景；点「✎ 编辑」改源码，平时看预览" spellcheck="false" style="display:none"></textarea>
  <div id="live"><div class="muted">← 选一个场景：这里就是工作区，按预览样式显示（对话/动作分开、点选项或「下一场」走分支）；要改文字点上方「✎ 编辑」。</div></div>
</div>
<div class="split" id="splitR"></div>
<div id="right">
  <div id="tabs"><span class="on" data-t="map">地图</span><span data-t="plan">企划</span><span data-t="synopsis">📖大纲</span><span data-t="details">📒详情</span><span data-t="frame">分支</span><span data-t="doc">顾问</span><span data-t="diag">诊断修复</span><span data-t="play">试玩</span><span data-t="stat">统计</span><span data-t="help">帮助</span></div>
  <div id="pane"></div>
</div></main>
<div id="modal"><div id="modalbox"></div></div>
<div id="setup"><div id="setupbox">
  <h2 id="su_h2">新建剧本 · 企划向导</h2>
  <div class="muted" id="su_hint" style="font-size:13px;margin-bottom:8px">选好类型/背景/规模与角色，先出企划蓝图(可审可改)，再落地正文。</div>
  <div class="row" id="su_projrow"><label>新项目名（每本一个独立项目，便于同时写多个）</label><input id="su_proj" placeholder="如：雪夜密室（留空＝写入当前项目）"></div>
  <div class="g2">
    <div class="row"><label>游戏类型</label><select id="su_type"></select></div>
    <div class="row"><label>世界背景</label><select id="su_setting"></select></div>
  </div>
  <div class="row"><label>书名（可留空，自动）</label><input id="su_title" placeholder="如：雪夜密室"></div>
  <div class="row"><label>一句话设定 *</label><textarea id="su_premise" rows="2" placeholder="如：暴雪封山的温泉旅馆，老板死于密室，五名住客各怀心事"></textarea></div>
  <div class="g3">
    <div class="row"><label>篇幅(决定长度)</label><select id="su_len"><option>短篇</option><option selected>中篇</option><option>长篇</option><option>巨制</option></select></div>
    <div class="row"><label>结局档(恋爱)</label><select id="su_end"><option value="3">3档(True/Good/Bad)</option><option value="2">2档(True/Bad)</option></select></div>
    <div class="row"><label>每单元场数(非galgame)</label><input id="su_per" type="number" value="5" min="2" max="12"></div>
  </div>
  <input id="su_common" type="hidden" value="3">
  <div class="row" style="border-top:1px solid #0001;padding-top:10px">
    <label>角色（可手填，也可批量随机起名；几个角色就加几行）</label>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px">
      数量<input id="su_nn" type="number" value="8" min="1" max="40" style="width:60px">
      性别<select id="su_ng" style="width:80px"><option value="">不限</option><option>女</option><option>男</option></select>
      <button onclick="batchNames()" id="bnames">🎲 批量随机起名</button>
      <button class="ghost" onclick="addRow()">＋ 添加空白角色</button>
      <button class="ghost" onclick="document.getElementById('rostbody').innerHTML=''">清空</button>
    </div>
    <div class="pool" id="namepool"></div>
    <table class="rost"><thead><tr><th>姓名</th><th>性别</th><th>年龄</th><th>职业</th><th>身份(可选)</th><th>补充</th><th></th></tr></thead><tbody id="rostbody"></tbody></table>
  </div>
  <div class="row" style="display:flex;gap:8px;justify-content:flex-end;border-top:1px solid #0001;padding-top:12px">
    <span id="su_stat" class="muted" style="margin-right:auto"></span>
    <button class="ghost" onclick="closeSetup()">取消</button>
    <button onclick="createPlan(false)" id="bplan">生成企划(先审)</button>
    <button onclick="createPlan(true)" id="bfull">直接生成全本</button>
  </div>
</div></div>
<script>
let FLOW=null, cur=null, tab='map';
let aff={}, flags={}, hist=[], pcur=null, seen=new Set(), WEAK=[];
async function j(u,o){const r=await fetch(u,o);return r.json();}
// ====== 内置主题化对话框（替代浏览器默认 alert/confirm/prompt）======
function _esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function closeModal(){document.getElementById('modal').style.display='none';document.getElementById('modalbox').innerHTML='';}
function uiAlert(msg,title){return new Promise(res=>{const b=document.getElementById('modalbox');
 b.innerHTML=`<h3>${_esc(title||'提示')}</h3><div class="mmsg">${_esc(msg)}</div><div class="mbtns"><button id="_ok">确定</button></div>`;
 document.getElementById('modal').style.display='flex';
 b.querySelector('#_ok').onclick=()=>{closeModal();res();};b.querySelector('#_ok').focus();});}
function uiConfirm(msg,title,danger){return new Promise(res=>{const b=document.getElementById('modalbox');
 b.innerHTML=`<h3>${_esc(title||'确认')}</h3><div class="mmsg">${_esc(msg)}</div><div class="mbtns"><button class="ghost" id="_no">取消</button><button class="${danger?'danger':''}" id="_yes">${danger?'删除':'确定'}</button></div>`;
 document.getElementById('modal').style.display='flex';
 b.querySelector('#_no').onclick=()=>{closeModal();res(false);};
 b.querySelector('#_yes').onclick=()=>{closeModal();res(true);};b.querySelector('#_yes').focus();});}
function uiPrompt(title,fields,okText){return new Promise(res=>{const b=document.getElementById('modalbox');
 const body=fields.map((f,i)=>{const id='_f'+i;let ctl;
   if(f.type=='select')ctl=`<select id="${id}">`+f.options.map(o=>`<option value="${_esc(o.value!==undefined?o.value:o)}" ${(''+(f.value||''))==(''+(o.value!==undefined?o.value:o))?'selected':''}>${_esc(o.label||o)}</option>`).join('')+`</select>`;
   else if(f.type=='textarea')ctl=`<textarea id="${id}" rows="${f.rows||3}" placeholder="${_esc(f.ph||'')}">${_esc(f.value||'')}</textarea>`;
   else ctl=`<input id="${id}" type="${f.type||'text'}" value="${_esc(f.value||'')}" placeholder="${_esc(f.ph||'')}">`;
   return `<div class="mfield"><label>${_esc(f.label)}</label>${ctl}</div>`;}).join('');
 b.innerHTML=`<h3>${_esc(title)}</h3>${body}<div class="mbtns"><button class="ghost" id="_no">取消</button><button id="_yes">${_esc(okText||'确定')}</button></div>`;
 document.getElementById('modal').style.display='flex';
 const first=b.querySelector('input,select,textarea');if(first)first.focus();
 b.querySelector('#_no').onclick=()=>{closeModal();res(null);};
 b.querySelector('#_yes').onclick=()=>{const out={};fields.forEach((f,i)=>{out[f.key]=b.querySelector('#_f'+i).value.trim();});closeModal();res(out);};});}
document.addEventListener('keydown',e=>{if(e.key=='Escape'&&document.getElementById('modal').style.display=='flex')closeModal();});
async function refreshUndo(){try{const u=await j('/api/undostack');const b=document.getElementById('bundo');
 if(b){b.disabled=!u.n;b.textContent=u.n?('↶ 撤销'+(u.last?'（'+u.last.slice(0,10)+'）':'')):'↶ 撤销';}}catch(e){}}
async function doUndo(){const r=await j('/api/undo',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
 if(!r.ok){uiAlert(r.err||'无法撤销');return;}
 if(r.switched){await reInit();}else{await loadFlow();if(tab=='map')renderMap();else renderPane();}
 await uiAlert('已撤销：'+(r.label||''),'撤销');}
async function loadFlow(){FLOW=await j('/api/flow');
 try{const d=await j('/api/bible');window._sideBible=d.exists?JSON.parse(d.raw):{};}catch(e){window._sideBible={};}
 buildSide();updateWordStats();await loadVal();await loadNext();await refreshUndo();
 if((!cur||!FLOW.scenes[cur])&&FLOW.order.length)openScene(FLOW.start);else if(cur&&FLOW.scenes[cur])renderLive(cur);
 if(tab=='play')playStart2();else renderPane();}
function wordStats(){const by={};let total=0;   // 从 FLOW 实时算中文字数(去标记)，按线分组
 (FLOW.order||[]).forEach(id=>{const s=FLOW.scenes[id];if(!s)return;let w=0;
   s.lines.forEach(l=>{if(l.t=='say'||l.t=='narr')w+=((l.text||'').match(/[一-鿿]/g)||[]).length;
     else if(l.t=='choice')(l.ref.options||[]).forEach(o=>w+=((o.text||'').match(/[一-鿿]/g)||[]).length);});
   by[s.route]=(by[s.route]||0)+w;total+=w;});
 return {by,total};}
function fmtW(n){return n>=10000?(n/10000).toFixed(1)+'万':n;}
function estHours(n){return n/26000;}   // 含演出/选择/回看，约 2.6万字/h 体验(中值)
function hoursLabel(n){const h=estHours(n);return h<0.95?Math.round(h*60)+'分钟':h.toFixed(1)+'h';}
function updateWordStats(){const el=document.getElementById('wcstat');if(!el||!FLOW)return;const st=wordStats();
 el.textContent=`📊 ${fmtW(st.total)}字 · 约 ${hoursLabel(st.total)}`;
 // 各线明细(供点击/hover)
 const order=Object.keys(st.by).sort((a,b)=>(a=='共通线'?-1:b=='共通线'?1:a=='结局'?1:b=='结局'?-1:a<b?-1:1));
 window._wcDetail='各线字数 / 预估时长：\n'+order.map(r=>`  ${labelRoute(r)}：${fmtW(st.by[r])}字 · ${hoursLabel(st.by[r])}`).join('\n')
   +`\n——\n合计：${st.total}字 · 约 ${hoursLabel(st.total)}（按 ~2.6万字/小时含演出估算）`;}
async function loadNext(){try{const d=await j('/api/next');WEAK=d.weak||[];
  document.getElementById('nextbar').innerHTML=`<b>下一步：</b>${esc(d.next)}　<span class="muted">${esc(d.tip||'')}</span>`
   +(WEAK.length?`　<span class="muted">弱场 ${WEAK.length}</span>`:'');}catch(e){}}
async function loadVal(){try{const v=await j('/api/validate');window._iss=v.issues;}catch(e){}}
let _sideFold=new Set();
function toggleSide(r){if(_sideFold.has(r))_sideFold.delete(r);else _sideFold.add(r);buildSide();}
function buildSide(){const by={};FLOW.order.forEach(id=>{const s=FLOW.scenes[id];(by[s.route]=by[s.route]||[]).push(s);});
 // 期望线序：共通线(主线) → 各女主/角色线 → 其它已有线 → 结局(永远最后)
 const bible=window._sideBible||{};const heroes=(bible.heroines||[]).map(h=>h&&h.name).filter(Boolean);
 let order=['共通线',...heroes.map(h=>h+'线')];
 FLOW.routes.forEach(r=>{if(r!=='结局'&&!order.includes(r))order.push(r);});
 order.push('结局');order=[...new Set(order)];
 let h='';
 order.forEach(r=>{const scenes=by[r]||[];const exists=scenes.length>0;const folded=_sideFold.has(r);
   const genBtn=`<button class="sgen" onclick='event.stopPropagation();genRoute("${r}")' title="${exists?'按架构重新生成本线全部场景(覆盖·可撤销)':'按架构自动生成本线'}">${exists?'↻':'✨生成'}</button>`;
   h+=`<h4 onclick='toggleSide("${r}")' style="cursor:pointer"><span style="overflow:hidden;text-overflow:ellipsis">${folded?'▸':'▾'} ${labelRoute(r)} <small style="opacity:.55;font-weight:400">${exists?scenes.length+'场':'未生成'}</small></span>${genBtn}</h4>`;
   if(!folded)scenes.forEach(s=>{h+=`<a class="${s.isEnd?'end':''} ${s.id==cur?'sel':''}" onclick='openScene("${s.id}")'>${esc(s.title)} <small>${s.id.split('/')[1]||''}</small></a>`;});});
 document.getElementById('side').innerHTML=h;}
async function genRoute(r){const exists=(FLOW.routes||[]).includes(r);
 if(exists&&!(await uiConfirm(`重新生成「${labelRoute(r)}」全部场景？\n会按当前企划架构覆盖现有内容（自动备份·可撤销）。`,'重新生成本线',true)))return;
 const sb=document.getElementById('side');sb.style.opacity=.5;
 document.getElementById('stat').textContent=(exists?'重新生成':'生成')+'「'+labelRoute(r)+'」中…(LLM·稍候)';
 const rr=await j('/api/genroute',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({route:r})});
 sb.style.opacity=1;
 if(rr.ok){await loadFlow();if(tab=='map'&&typeof renderMap=='function')renderMap();await uiAlert(`已生成「${labelRoute(r)}」${rr.scenes} 场。`,'完成');}
 else uiAlert(rr.err||'生成失败');}
function labelRoute(r){return r=='共通线'?'共通线（主线）':r;}
let _mode='preview';
function setMode(m){_mode=m;const ed=document.getElementById('ed'),lv=document.getElementById('live'),bs=document.getElementById('bsave'),bt=document.getElementById('btoggle');
 // preview = 所见即所得·可直接改台词(随时)；edit = 源码模式·改结构(@bg/选项/跳转)
 if(m=='edit'){ed.style.display='block';lv.style.display='none';bs.style.display='';bt.textContent='👁 预览';ed.focus();}
 else{ed.style.display='none';lv.style.display='block';bs.style.display='none';bt.textContent='⌨ 源码';if(cur)renderLive(cur);}}
function linesToRaw(lines){const out=[];   // 把渲染用的 lines 序列化回方言 raw（供预览内联编辑保存）
 lines.forEach(ln=>{
  if(ln.t=='dir')out.push('@'+ln.key+(ln.arg?' '+ln.arg:''));
  else if(ln.t=='say')out.push(ln.who+(ln.emo?'（'+ln.emo+'）':'')+'：'+ln.text);
  else if(ln.t=='narr')out.push(ln.text);
  else if(ln.t=='fx')out.push(ln.eff);
  else if(ln.t=='cond')out.push('? '+ln.cond+(ln.goto?' -> goto '+ln.goto:''));
  else if(ln.t=='goto')out.push('-> goto '+ln.goto);
  else if(ln.t=='choice'){out.push('* '+(ln.ref.prompt||'选择'));(ln.ref.options||[]).forEach(o=>{
    let s='  - '+o.text;(o.effects||[]).forEach(e=>s+=' -> '+e);if(o.goto)s+=' -> goto '+o.goto;out.push(s);});}
 });
 return out.join('\n\n')+'\n';}
let _liveTimer=null;
function scheduleLiveSave(){clearTimeout(_liveTimer);document.getElementById('stat').textContent='编辑中…';_liveTimer=setTimeout(liveSave,1000);}
async function liveSave(){if(!cur||!FLOW.scenes[cur])return;const lines=FLOW.scenes[cur].lines;
 const bgseg={};
 document.querySelectorAll('#live .led').forEach(el=>{const i=+el.dataset.li,f=el.dataset.f||'text';const v=el.innerText.replace(/\n+/g,' ').trim();
   if(!lines[i])return;
   if(f=='who')lines[i].who=v;
   else if(f=='emo')lines[i].emo=v;
   else if(f=='arg')lines[i].arg=v;
   else if(f=='cond')lines[i].cond=v;
   else if(f=='opt'){const o=lines[i].ref&&lines[i].ref.options[+el.dataset.opt];if(o)o.text=v;}
   else if(f.indexOf('bg')==0){(bgseg[i]=bgseg[i]||{})[f.slice(2)]=v;}
   else lines[i].text=v;
 });
 Object.keys(bgseg).forEach(i=>{const sg=bgseg[i],c=(lines[i].arg||'').split('/');
   lines[i].arg=[(sg['0']!==undefined?sg['0']:(c[0]||'')),(sg['1']!==undefined?sg['1']:(c[1]||'')),(sg['2']!==undefined?sg['2']:(c[2]||''))].join('/');});
 const raw=(window._curFront?window._curFront+'\n\n':'')+linesToRaw(lines);   // 拼回 frontmatter,防丢失
 const silent=_autoSnapped;_autoSnapped=true;
 document.getElementById('ed').value=raw;
 const r=await j('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:cur,raw,silent})});
 document.getElementById('stat').textContent=r.ok?('✓ 已自动保存 '+new Date().toLocaleTimeString().slice(0,8)):('保存失败:'+(r.err||''));
 if(r.ok)try{const f=await j('/api/flow');FLOW=f;buildSide();await loadVal();}catch(e){}}  // 后台刷新数据，不重绘当前预览(光标不跳)
function toggleMode(){if(!cur){uiAlert('先在左侧选一个场景');return;}setMode(_mode=='edit'?'preview':'edit');}
async function openScene(id){cur=id;_autoSnapped=false;const d=await j('/api/scene?id='+encodeURIComponent(id));
 const fm=(d.raw||'').match(/^---[\s\S]*?---/);window._curFront=fm?fm[0]:'';   // 记住 frontmatter,内联编辑保存时拼回(防丢失)
 document.getElementById('curid').textContent=id;document.getElementById('ed').value=d.raw;
 document.getElementById('stat').textContent=d.exists?'':'（新场景，保存即创建）';
 buildSide();setMode(_mode);}
function stageLabel(id){const s=FLOW.scenes[id];if(!s)return '';const route=s.route;
 if(route=='结局')return '尘埃落定';
 const same=FLOW.order.filter(x=>FLOW.scenes[x].route==route);const i=same.indexOf(id),n=same.length;const r=n<=1?0:i/(n-1);
 if(route=='共通线')return r<0.5?'初识·陌生':(r<0.85?'渐熟·好感苗头':'被迫抉择');
 if(route.endsWith('线'))return r<0.2?'独处·渐熟':(r<0.5?'靠近·心动':(r<0.78?'交心/波折':'告白·恋人前夜'));
 return '';}
function renderLive(id){const el=document.getElementById('live');if(!el)return;
 if(!FLOW||!FLOW.scenes[id]){el.innerHTML='<div class="muted">（新场景，保存后显示预览/走查）</div>';return;}
 const s=FLOW.scenes[id];let h=`<div class="bc">${labelRoute(s.route)} · ${esc(s.title)}　<small>${esc(id)}</small></div>`;
 const bgi=s.lines.findIndex(l=>l.t=='dir'&&(l.key||'').toLowerCase()=='bg');
 const bg=bgi>=0?(s.lines[bgi].arg||''):'';
 const pp=bg?bg.split('/'):[];const stg=stageLabel(id);
 const ce=(i,f,v)=>`<span class="led" contenteditable="true" data-li="${i}" data-f="${f}">${esc((v||'').trim())}</span>`;
 if(bgi>=0||stg)h+=`<div class="livestatus">${bgi>=0?('📍'+ce(bgi,'bg0',pp[0])+' 🕐'+ce(bgi,'bg1',pp[1])+' ☁ '+ce(bgi,'bg2',pp[2])):''} ${stg?'💞 '+esc(stg):''}</div>`;
 let auto=null,hasC=false;
 s.lines.forEach((ln,i)=>{
  if(ln.t=='say')h+=`<div class="lsay"><b class="led nm" contenteditable="true" data-li="${i}" data-f="who">${esc(ln.who)}</b><span class="emo">（${ce(i,'emo',ln.emo)}）</span>：${ce(i,'text',ln.text)}</div>`;
  else if(ln.t=='narr')h+=`<div class="lnarr">${ce(i,'text',ln.text)}</div>`;
  else if(ln.t=='dir'&&(ln.key||'').toLowerCase()!='bg')h+=`<div class="ldir">〔${esc(ln.key)}：${ce(i,'arg',ln.arg)}〕</div>`;
  else if(ln.t=='fx')h+=`<div class="ldir">〔${esc(ln.eff)}〕</div>`;
  else if(ln.t=='choice'){hasC=true;h+=`<div class="lchoice">`+ln.ref.options.map((o,j)=>`<div class="opt2"><span class="led" contenteditable="true" data-li="${i}" data-f="opt" data-opt="${j}">${esc(o.text)}</span> <a class="gotolink" onclick='openScene("${o.goto}")'>→ ${o.goto||'(无目标)'}</a></div>`).join('')+`</div>`;}
  else if(ln.t=='cond'){h+=`<div class="lcond">若 ${ce(i,'cond',ln.cond)} → <a onclick='openScene("${ln.goto}")'>${ln.goto}</a></div>`;if(auto===null)auto=ln.goto;}
  else if(ln.t=='goto'){if(auto===null)auto=ln.goto;}
 });
 if(s.isEnd)h+=`<div class="lend">— ${esc(s.title)} · 终 —</div>`;
 else if(!hasC&&auto)h+=`<div class="lnext"><button onclick='openScene("${auto}")'>下一场 → ${auto}</button></div>`;
 else if(!hasC)h+=`<div class="ldir">（此场没有出口，可在「诊断修复」里处理）</div>`;
 h+=`<div class="muted" style="font-size:11px;margin-top:10px">✎ 所有文字（角色名/表情/台词/旁白/@bg/选项/条件）都可直接点改，自动保存；加场景/选项、改跳转用上面「⌨ 源码」。</div>`;
 el.innerHTML=h;el.scrollTop=0;
 el.querySelectorAll('.led').forEach(x=>x.addEventListener('input',scheduleLiveSave));}
async function save(){if(!cur)return;const b=document.getElementById('bsave');b.disabled=true;b.textContent='保存中…';
 clearTimeout(_autosaveTimer);
 const r=await j('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({id:cur,raw:document.getElementById('ed').value})});
 b.disabled=false;b.textContent='保存';document.getElementById('stat').textContent=r.ok?('已存 '+r.path):('错误:'+r.err);
 _autoSnapped=true;await loadFlow();if(r.ok)setMode('preview');}
let _autosaveTimer=null,_autoSnapped=false;
function scheduleAutosave(){clearTimeout(_autosaveTimer);_autosaveTimer=setTimeout(autosaveScene,1200);}
async function autosaveScene(){if(!cur||_mode!='edit')return;
 const raw=document.getElementById('ed').value;const silent=_autoSnapped;_autoSnapped=true;
 const st=document.getElementById('stat');st.textContent='自动保存中…';
 const r=await j('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:cur,raw,silent})});
 if(r.ok){st.textContent='✓ 已自动保存 '+new Date().toLocaleTimeString().slice(0,8);await loadFlow();}
 else st.textContent='自动保存失败:'+(r.err||'');}
async function regen(){if(!cur){uiAlert('先在左侧选一个场景');return;}
 const dial=document.getElementById('dial').value, nvar=+document.getElementById('nvar').value;
 if(!(await uiConfirm(`用 LLM 重写本场${dial?'（'+dial+'）':''}${nvar>1?'·出'+nvar+'版挑':''}？会覆盖当前内容（自动备份）。`,'LLM 重写')))return;
 const b=document.getElementById('bregen');b.disabled=true;b.textContent='生成中…';
 const r=await j('/api/gen',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:cur,dial,variants:nvar})});
 b.disabled=false;b.textContent='↻ 重写';
 if(!r.ok){document.getElementById('stat').textContent='错误:'+r.err;return;}
 if(r.variants){showVariants(r.variants);document.getElementById('stat').textContent='挑一个版本→';}
 else{document.getElementById('ed').value=r.raw;document.getElementById('stat').textContent='已重写（记得人工精修）';await loadFlow();}}
function showVariants(cands){tab='prev';markTab();const p=document.getElementById('pane');
 let h=`<div class="bc">${cur} · ${cands.length} 个候选，点「用这版」</div>`;
 cands.forEach((c,i)=>{h+=`<div class="vcard"><b>候选 ${i+1}</b> <button onclick='useVariant(${i})'>用这版</button><pre id="vc${i}">${esc(c)}</pre></div>`;});
 window._cands=cands;p.innerHTML=h;}
async function useVariant(i){document.getElementById('ed').value=window._cands[i];await save();}
async function exportAll(){const b=document.getElementById('bexp');b.disabled=true;b.textContent='导出中…';
 const r=await j('/api/export',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
 b.disabled=false;b.textContent='⬇ 导出全部';
 uiAlert(r.ok?`已导出 → ${r.dir}\n· 逐路线 txt + 全剧本合订\n· 网页阅读器 index.html\n· 故事线/ ${r.storylines} 条完整可玩路径\n· unity/ 结构化脚本（.json / .ink / .yarn + 变量对照）\n（派生只读，可随时重建）`:('导出失败：'+r.err),'导出');}
function markTab(){[...document.querySelectorAll('#tabs span')].forEach(s=>s.classList.toggle('on',s.dataset.t==tab));}
document.getElementById('tabs').onclick=e=>{if(!e.target.dataset.t)return;tab=e.target.dataset.t;markTab();
 if(tab=='play')playStart2();else renderPane();};
function renderPane(){const p=document.getElementById('pane');
 if(tab=='map'){renderMap();return;}
 if(tab=='stat'){renderStats();return;}
 if(tab=='doc'){renderDoc();return;}
 if(tab=='plan'){renderPlan();return;}
 if(tab=='frame'){renderFrame();return;}
 if(tab=='diag'){renderDiag();return;}
 if(tab=='synopsis'){renderSynopsis();return;}
 if(tab=='details'){renderDetails();return;}
 if(tab=='help'){p.innerHTML=CHEAT;return;}}
async function renderDetails(){const p=document.getElementById('pane');p.innerHTML='<div class="muted">加载…</div>';
 const d=await j('/api/details');window._detLocked=d.locked;
 if(!d.exists){p.innerHTML='<div class="muted" style="margin-bottom:8px">还没有设定详情。它<b>基于企划+大纲生成</b>——把大纲里提到的重要<b>事件/事物/角色/组织</b>逐条展开成设定词条，写正文时统一参照、不跑偏。</div><button onclick="detAct(\'regen\')" id="bdet">✨ 生成设定详情</button>';return;}
 const lk=d.locked;
 let h=`<div class="synbar">`
  +`<button class="ghost" onclick="detLock()">${lk?'🔓 解锁':'🔒 锁定'}</button>`
  +`<button class="ghost" onclick="detEdit()" id="bdetedit">✎ 编辑</button>`
  +`<button class="ghost" onclick="detAct('regen')" ${lk?'disabled':''} title="据企划+大纲重写">↻ 重新生成</button>`
  +`<span id="detst" class="muted" style="margin-left:auto">${lk?'🔒 已锁定·不受重构影响':''}</span></div>`;
 h+=`<div class="synbox" id="detview">${mdToHtml(d.md)}</div>`;
 h+=`<textarea id="detedit" style="display:none;width:100%;height:60vh;font:13px/1.7 ui-monospace,monospace;border:1px solid #0002;border-radius:6px;padding:8px;background:transparent;color:inherit">${esc(d.md)}</textarea>`;
 h+=`<div id="deteditbtns" style="display:none;margin-top:6px"><button onclick="detSave()">保存详情</button> <button class="ghost" onclick="renderDetails()">取消</button></div>`;
 p.innerHTML=h;}
function detEdit(){document.getElementById('detview').style.display='none';document.getElementById('detedit').style.display='block';document.getElementById('deteditbtns').style.display='block';document.getElementById('bdetedit').style.display='none';}
async function detSave(){const md=document.getElementById('detedit').value;
 const r=await j('/api/details',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'save',md})});
 if(r.ok){await uiAlert('设定详情已保存。写正文会据此统一设定。','已保存');renderDetails();}else uiAlert(r.err||'保存失败');}
async function detLock(){const r=await j('/api/details',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:window._detLocked?'unlock':'lock'})});
 if(r.ok)renderDetails();}
async function detAct(act){const st=document.getElementById('detst');const b=event&&event.target;if(b)b.disabled=true;
 if(st)st.textContent='据企划+大纲撰写详情中…(LLM)';
 const r=await j('/api/details',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:act})});
 if(!r.ok){if(st)st.textContent='';if(b)b.disabled=false;uiAlert(r.err||'失败');return;}
 renderDetails();}
async function renderSynopsis(){const p=document.getElementById('pane');p.innerHTML='<div class="muted">加载…</div>';
 const d=await j('/api/synopsis');window._synLocked=d.locked;
 if(!d.exists){p.innerHTML='<div class="muted" style="margin-bottom:8px">还没有故事大纲。它<b>基于企划生成</b>、用于宏观指导后续正文——讲清整个故事、结构与每个分支结局，而非干巴巴缩写。</div><button onclick="synAct(\'regen\')" id="bsyn">✨ 生成故事大纲</button>';return;}
 const lk=d.locked;
 let h=`<div class="synbar">`
  +`<button class="ghost" onclick="synLock()">${lk?'🔓 解锁':'🔒 锁定'}</button>`
  +`<button class="ghost" onclick="synEdit()" id="bsynedit">✎ 编辑</button>`
  +`<button class="ghost" onclick="synAct('regen')" ${lk?'disabled':''} title="据最新企划重写(企划→大纲)">↻ 据企划重生</button>`
  +`<button class="ghost" onclick="synAct('to_bible')" title="把你对大纲的改动同步回企划(大纲→企划)">⤴ 同步到企划</button>`
  +`<span id="synst" class="muted" style="margin-left:auto">${lk?'🔒 已锁定·不受重构/重生影响':''}</span></div>`;
 h+=`<div class="synbox" id="synview">${mdToHtml(d.md)}</div>`;
 h+=`<textarea id="synedit" style="display:none;width:100%;height:60vh;font:13px/1.7 ui-monospace,monospace;border:1px solid #0002;border-radius:6px;padding:8px;background:transparent;color:inherit">${esc(d.md)}</textarea>`;
 h+=`<div id="syneditbtns" style="display:none;margin-top:6px"><button onclick="synSave()">保存大纲</button> <button class="ghost" onclick="renderSynopsis()">取消</button> <span class="muted" style="font-size:12px">markdown：# 标题 / ## 小节 / &gt; logline / **重点** / - 列表</span></div>`;
 p.innerHTML=h;}
function synEdit(){document.getElementById('synview').style.display='none';document.getElementById('synedit').style.display='block';document.getElementById('syneditbtns').style.display='block';document.getElementById('bsynedit').style.display='none';}
async function synSave(){const md=document.getElementById('synedit').value;
 const r=await j('/api/synopsis',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'save',md})});
 if(r.ok){await uiAlert('大纲已保存。要让企划也跟着改，点「⤴ 同步到企划」。','已保存');renderSynopsis();}else uiAlert(r.err||'保存失败');}
async function synLock(){const r=await j('/api/synopsis',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:window._synLocked?'unlock':'lock'})});
 if(r.ok)renderSynopsis();}
async function synAct(act){const st=document.getElementById('synst');const b=event&&event.target;if(b)b.disabled=true;
 if(st)st.textContent=(act=='to_bible'?'把大纲改动同步回企划中…(LLM)':'据企划重写大纲中…(LLM)');
 const r=await j('/api/synopsis',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:act})});
 if(!r.ok){if(st)st.textContent='';if(b)b.disabled=false;uiAlert(r.err||'失败');return;}
 if(act=='to_bible'){await uiAlert(r.msg||'已同步到企划','完成');}
 renderSynopsis();}
function mdToHtml(md){return esc(md)
 .replace(/^### (.*)$/gm,'<h4>$1</h4>').replace(/^## (.*)$/gm,'<h3>$1</h3>').replace(/^# (.*)$/gm,'<h2>$1</h2>')
 .replace(/^&gt; (.*)$/gm,'<blockquote>$1</blockquote>').replace(/^[\-\*] (.*)$/gm,'<li>$1</li>')
 .replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/(<li>.*?<\/li>)(?!<li>)/gs,'<ul>$1</ul>')
 .replace(/\n{2,}/g,'<br><br>').replace(/\n/g,'<br>');}
const FRAME_TYPES={common:['开场','邂逅','日常','升温','过渡','分歧'],route:['序','契机','升温','日常','过渡','误会','和解','転','危机','急']};
const BEAT_DESC={开场:'立处境/世界',邂逅:'某女主登场(填她名字)',日常:'生活质感·轻',升温:'相处升好感·心动(共通线填女主名=单独铺垫)',过渡:'承上启下',分歧:'分流到各女主线',序:'进入她的世界',契机:'给走近的具体理由',误会:'一次挫折',和解:'修复更近',転:'揭真相/反转(主抉择)',危机:'至暗',急:'高潮告白'};
async function renderFrame(){const p=document.getElementById('pane');const d=await j('/api/bible');
 if(!d.exists){p.innerHTML='<div class="muted">还没有企划。先「✨新建项目」。</div>';return;}
 let b;try{b=JSON.parse(d.raw);}catch(e){p.innerHTML='企划数据异常';return;}
 const gt=(b._meta||{}).gametype||'galgame恋爱';window._fbible=b;
 if(gt!='galgame恋爱'){p.innerHTML=`<div class="muted">「框架」可视化编辑目前支持 <b>galgame恋爱</b>。<br>其它类型用固定结构骨架——可在「企划」改内容、用新建向导的<b>篇幅</b>调长度。</div>`;return;}
 let fb=(b._meta&&b._meta.beats)?JSON.parse(JSON.stringify(b._meta.beats)):null;
 if(!fb){const hs=(b._meta&&b._meta.heroines)||(b.heroines||[]).map(h=>h.name);
   fb={common:[{type:'开场'}].concat(hs.flatMap(h=>[{type:'邂逅',hero:h}])).concat([{type:'日常'},{type:'分歧'}]),routes:{}};
   hs.forEach(h=>fb.routes[h]=[{type:'序'},{type:'契机'},{type:'升温'},{type:'误会'},{type:'和解'},{type:'転'},{type:'危机'},{type:'急'}]);}
 window._fb=fb;
 const heroines=Object.keys(fb.routes);
 let h=`<div class="muted" style="font-size:12px;margin-bottom:8px">拖不动就用 ↑↓ 调序。节点=剧情功能(契机/升温/转折…)，可增删改、可多次出现。改完「保存框架并重生成」按新结构铺正文(只重生成受影响场)。</div>`;
 h+=frameCol('共通线（主线）','common',fb.common,FRAME_TYPES.common,true);
 heroines.forEach(hn=>{h+=frameCol(hn+'线','routes.'+hn,fb.routes[hn],FRAME_TYPES.route,false);});
 h+=`<div class="mbtns" style="position:sticky;bottom:0;background:inherit;padding-top:8px"><span id="fstat" class="muted" style="margin-right:auto"></span><button onclick="frameSave(false)">保存框架</button><button onclick="frameSave(true)">保存并重生成</button></div>`;
 p.innerHTML=h;}
function frameCol(label,path,beats,types,isCommon){
 let h=`<h4 style="color:#7b5ea7;margin:12px 0 4px">${esc(label)} <small class="muted">${beats.length}节点</small></h4><div data-col="${path}">`;
 beats.forEach((bt,i)=>{
   const opts=types.map(t=>`<option ${t==bt.type?'selected':''}>${t}</option>`).join('');
   h+=`<div class="acard" style="display:flex;align-items:center;gap:5px" data-i="${i}">
     <select class="fbtype" style="width:74px">${opts}</select>`
     +(isCommon?`<input class="fbhero" placeholder="女主名(邂逅/升温填)" value="${esc(bt.hero||'')}" style="width:120px">`:'')
     +`<span class="muted" style="flex:1;font-size:11px">${esc(BEAT_DESC[bt.type]||'')}</span>
       <button class="ghost" onclick="fbMove('${path}',${i},-1)">↑</button>
       <button class="ghost" onclick="fbMove('${path}',${i},1)">↓</button>
       <button class="ghost" onclick="fbDup('${path}',${i})" title="复制">⧉</button>
       <button class="danger" onclick="fbDel('${path}',${i})">✕</button></div>`;});
 h+=`</div><button class="ghost" onclick="fbAdd('${path}')" style="margin:4px 0">＋ 加节点</button>`;
 return h;}
function fbGet(path){return path=='common'?window._fb.common:window._fb.routes[path.split('.')[1]];}
function fbCommit(){document.querySelectorAll('[data-col]').forEach(col=>{const arr=fbGet(col.dataset.col);
  col.querySelectorAll('[data-i]').forEach(row=>{const i=+row.dataset.i;if(!arr[i])return;
    arr[i].type=row.querySelector('.fbtype').value;const he=row.querySelector('.fbhero');
    if(he){const v=he.value.trim();if(v)arr[i].hero=v;else delete arr[i].hero;}});});}
function fbMove(path,i,d){fbCommit();const a=fbGet(path);const j=i+d;if(j<0||j>=a.length)return;[a[i],a[j]]=[a[j],a[i]];renderFrame2();}
function fbDup(path,i){fbCommit();const a=fbGet(path);a.splice(i+1,0,JSON.parse(JSON.stringify(a[i])));renderFrame2();}
function fbDel(path,i){fbCommit();const a=fbGet(path);if(a.length<=1)return;a.splice(i,1);renderFrame2();}
function fbAdd(path){fbCommit();const a=fbGet(path);a.push({type:path=='common'?'升温':'升温'});renderFrame2();}
function renderFrame2(){const p=document.getElementById('pane');const fb=window._fb;const heroines=Object.keys(fb.routes);
 let h=`<div class="muted" style="font-size:12px;margin-bottom:8px">节点=剧情功能，可增删改序、可多次出现。改完「保存框架并重生成」。</div>`;
 h+=frameCol('共通线（主线）','common',fb.common,FRAME_TYPES.common,true);
 heroines.forEach(hn=>{h+=frameCol(hn+'线','routes.'+hn,fb.routes[hn],FRAME_TYPES.route,false);});
 h+=`<div class="mbtns" style="position:sticky;bottom:0;background:inherit;padding-top:8px"><span id="fstat" class="muted" style="margin-right:auto"></span><button onclick="frameSave(false)">保存框架</button><button onclick="frameSave(true)">保存并重生成</button></div>`;
 p.innerHTML=h;}
async function frameSave(regen){fbCommit();const b=window._fbible;if(!b._meta)b._meta={};b._meta.beats=window._fb;
 const st=document.getElementById('fstat');st.textContent='保存中…';
 const r=await j('/api/bible',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bible:b})});
 if(!r.ok){st.textContent='错误:'+r.err;return;}
 if(regen){st.textContent='按新框架重生成受影响场…(可能 1-2 分钟)';
   const r2=await j('/api/build',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({changed:true})});
   if(r2.ok){await loadFlow();await uiAlert('已按新框架重生成。地图/全流程已更新。','完成');}else st.textContent='重生成失败:'+r2.err;}
 else uiAlert('框架已保存。点「保存并重生成」让正文按新结构落地。','已保存');}
let _docRoute='', _lastAdvice='';
function renderDoc(){const p=document.getElementById('pane');const routes=FLOW?FLOW.routes:[];
 let opts=routes.map(r=>`<option ${r==_docRoute?'selected':''}>${labelRoute(r)}|${r}</option>`).join('');
 p.innerHTML=`<button onclick="runAudit()" id="baud" style="width:100%;margin-bottom:8px">🔍 整本一致性审计（伏笔/线索/人物/节奏/结局）</button>
   <div style="margin:8px 0">本场诊断＋一键应用：当前 <b>${esc(cur||'—')}</b>
     <button onclick="docScene()" id="bds">诊断本场</button></div>
   <div style="margin:8px 0">整线诊断：<select id="docsel">${opts}</select> <button onclick="runDoc()" id="bdoc">诊断本线</button></div>
   <div id="docout" class="muted">整本审计＝通读全剧给报告；本场诊断后可「按建议重写本场」。</div>`;}
async function runAudit(){const b=document.getElementById('baud');b.disabled=true;b.textContent='通读全本审计中…(LLM·稍候)';
 const d=await j('/api/audit');b.disabled=false;b.textContent='🔍 整本一致性审计';
 document.getElementById('docout').innerHTML=d.ok?`<pre style="white-space:pre-wrap;font:13px/1.7 system-ui">${esc(d.report)}</pre>`:('错误:'+esc(d.err||''));}
async function runDoc(){let r=document.getElementById('docsel').value;r=r.split('|').pop();_docRoute=r;
 const o=document.getElementById('docout');o.textContent='诊断中…（LLM）';
 const d=await j('/api/doctor?route='+encodeURIComponent(r));
 o.innerHTML=d.ok?`<pre style="white-space:pre-wrap;font:13px/1.7 system-ui">${esc(d.report)}</pre>`:('错误:'+esc(d.err||''));}
async function docScene(){if(!cur){uiAlert('先在左侧选一个场景');return;}
 const o=document.getElementById('docout');o.innerHTML='诊断本场中…（LLM）';
 const d=await j('/api/doctor?scene='+encodeURIComponent(cur));
 if(!d.ok){o.innerHTML='错误:'+esc(d.err||'');return;}
 _lastAdvice=d.report;
 o.innerHTML=`<div style="margin-bottom:6px"><button onclick="applyAdvice()">✅ 按建议重写本场</button> <span class="muted">${esc(cur)}</span></div>`
  +`<pre style="white-space:pre-wrap;font:13px/1.7 system-ui">${esc(d.report)}</pre>`;}
async function applyAdvice(){if(!cur||!_lastAdvice){uiAlert('先诊断本场');return;}
 if(!(await uiConfirm('按上面的剧作建议用 LLM 重写本场？会覆盖当前内容（可撤销）。','按建议重写')))return;
 const r=await j('/api/applyadvice',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scene:cur,advice:_lastAdvice})});
 if(r.ok){document.getElementById('ed').value=r.raw;await loadFlow();await uiAlert('已按建议重写本场（在编辑器/预览查看，可撤销）。','完成');}
 else uiAlert(r.err||'失败');}
const PLAN_COMMON=[['concept','一句话核心卖点'],['theme','贯穿主题'],['stage','舞台/背景']];
const PLAN={
 'galgame恋爱':{singles:[['branch_prompt','分歧点提示语'],['bad_share','通用 Bad End']],
   arrays:[{key:'heroines',label:'女主',f:[['name','名字'],['archetype','原型/萌点'],['appearance','外貌'],['voice','声口'],['core','真实内核'],['background','成长背景/社会人际关系'],['life','人生重大经历/转折'],['wound','核心创伤/痛点(各女主忌雷同)'],['knife','本线最催泪的一刀'],['keepsake.item','核心信物(名+材质·全线唯一)'],['keepsake.detail','信物刻字/标志细节'],['keepsake.owner','信物归属(哪位家人·在世/已故)'],['keepsake.damage','信物损坏/求修原因'],['secret','秘密'],['setup','共通线埋的钩子'],['turn','她线真相(転)'],['true_end','True End'],['good_end','Good End']]},
           {key:'supporting',label:'配角/次要角色',f:[['name','名字'],['role','身份/与主角关系'],['desc','简介'],['voice','声口']]}]},
 '侦探推理':{singles:[['victim','被害/案情'],['truth','真相(谁·如何·为何)']],
   arrays:[{key:'suspects',label:'嫌疑人',f:[['name','名字'],['motive','动机'],['alibi','不在场说辞'],['is_culprit','是否真凶(true/false)'],['clue','指向TA的线索'],['red_herring','红鲱鱼(无辜隐情)']]}]},
 '恐怖生存':{singles:[['threat.name','威胁名'],['threat.nature','本质'],['threat.rule','行动规律/弱点'],['truth','真相'],['survive_end','生还结局'],['bad_end','惨死结局']],
   arrays:[{key:'companions',label:'同伴',f:[['name','名字'],['voice','声口'],['fate','下场']]}]},
 '多线抉择':{singles:[['dilemma','核心两难'],['light_end','光明结局'],['gray_end','灰色结局'],['dark_end','黑暗结局']],
   arrays:[{key:'characters',label:'群像角色',f:[['name','名字'],['voice','声口'],['stance','立场'],['stake','利害']]},
           {key:'crossroads',label:'抉择点',f:[['title','标题'],['summary','情境'],['good','良知选项'],['hard','现实选项']]}]},
 '养成模拟':{singles:[['common_end','平凡结局'],['mentor.name','培养者名'],['mentor.voice','培养者声口']],
   arrays:[{key:'stats',label:'属性',f:[['name','属性名'],['desc','含义'],['ending','专属结局']]}]},
 '文字解谜':{singles:[['goal','最终目标'],['truth','真相'],['win_end','通关结局'],['trap_end','困住结局']],
   arrays:[{key:'puzzles',label:'谜题房',f:[['title','标题'],['summary','情境与线索'],['clue','解法关键']]}]},
};
function getp(o,path){return path.split('.').reduce((a,k)=>(a==null?a:a[k]),o);}
function setp(o,path,v){const ks=path.split('.');let a=o;for(let i=0;i<ks.length-1;i++){const k=ks[i];if(a[k]==null)a[k]=/^\d+$/.test(ks[i+1])?[]:{};a=a[k];}a[ks[ks.length-1]]=v;}
function pf(path,label,val,big){val=(val==null?'':val);
 const ctl=big?`<textarea data-p="${path}" rows="2">${esc(''+val)}</textarea>`:`<input data-p="${path}" value="${esc(''+val)}">`;
 return `<div class="mfield"><label>${esc(label)}</label>${ctl}</div>`;}
async function renderPlan(){const p=document.getElementById('pane');const d=await j('/api/bible');
 if(!d.exists){p.innerHTML='<div class="muted">还没有企划。点顶部「✨新建项目」用向导生成。</div>';return;}
 let b;try{b=JSON.parse(d.raw);}catch(e){p.innerHTML='<div class="diag-bad">企划数据异常，请用「✨新建项目」重建。</div>';return;}
 renderPlanBody(b);}
const PLAN_BIG=['secret','core','turn','setup','summary','clue','stake','ending','desc','keepsake.owner','background','life','wound','knife'];
function renderPlanBody(b){const p=document.getElementById('pane');window._bible=b;
 const gt=(b._meta||{}).gametype||'galgame恋爱';const cfg=PLAN[gt]||PLAN['galgame恋爱'];
 let h=`<div class="muted" style="font-size:12px;margin-bottom:8px">类型：${gt}。可增删角色、改设定；改完点「保存企划」，要让正文跟着变点「保存并重生成受影响场」。</div>`;
 h+=pf('_meta.title','书名',getp(b,'_meta.title'));
 PLAN_COMMON.forEach(([k,l])=>h+=pf(k,l,b[k],true));
 h+=`<h4 style="color:#7b5ea7;margin:10px 0 2px">主角</h4>`+pf('protagonist.name','名字',getp(b,'protagonist.name'))+pf('protagonist.desc','处境',getp(b,'protagonist.desc'),true)+pf('protagonist.voice','声口',getp(b,'protagonist.voice'));
 cfg.singles.forEach(([k,l])=>h+=pf(k,l,getp(b,k),true));
 cfg.arrays.forEach(arr=>{h+=`<h4 style="color:#7b5ea7;margin:12px 0 2px;display:flex;align-items:center;gap:8px">${arr.label}<button class="ghost" style="font-size:11px;padding:2px 8px" onclick="addArrItem('${arr.key}')">＋ 添加</button></h4>`;
   (getp(b,arr.key)||[]).forEach((it,idx)=>{h+=`<div class="acard" data-arr="${arr.key}" data-idx="${idx}"><div style="text-align:right;margin:-2px 0 2px"><button class="ghost" style="font-size:11px;padding:1px 7px;color:#d66" onclick="delArrItem('${arr.key}',${idx})">🗑 删除本项</button></div>`+arr.f.map(([k,l])=>pf(arr.key+'.'+idx+'.'+k,l,getp(it,k),PLAN_BIG.includes(k))).join('')+`</div>`;});});
 h+=`<details style="margin-top:10px"><summary class="muted" style="font-size:12px;cursor:pointer">原始数据（高级·谨慎）</summary><textarea id="rawbible" style="width:100%;height:30vh;font:11px/1.4 ui-monospace,monospace">${esc(JSON.stringify(b,null,2))}</textarea><button class="ghost" onclick="saveRawBible()" style="margin-top:4px">保存原始数据</button></details>`;
 h+=`<div class="mbtns" style="position:sticky;bottom:0;background:inherit;padding-top:8px"><span id="planstat" class="muted" style="margin-right:auto"></span><button onclick="savePlanForm(false)">保存企划</button><button onclick="savePlanForm(true)">保存并重生成受影响场</button></div>`;
 p.innerHTML=h;}
function collectPlan(){const b=window._bible;document.querySelectorAll('#pane [data-p]').forEach(el=>{let v=el.value;const path=el.dataset.p;
   if(path.endsWith('is_culprit'))v=(''+v).trim().toLowerCase()=='true';setp(b,path,v);});return b;}
function addArrItem(key){const b=collectPlan();if(!Array.isArray(getp(b,key)))setp(b,key,[]);getp(b,key).push({});renderPlanBody(b);
 const idx=getp(b,key).length-1;
 setTimeout(()=>{const el=document.querySelector(`#pane [data-arr="${key}"][data-idx="${idx}"]`);
   if(el){el.scrollIntoView({behavior:'smooth',block:'center'});const inp=el.querySelector('input,textarea');if(inp)inp.focus();}},60);}
async function delArrItem(key,idx){if(!(await uiConfirm('删除这一项？','删除',true)))return;const b=collectPlan();getp(b,key).splice(idx,1);renderPlanBody(b);}
async function savePlanForm(regen){const b=collectPlan();
 const st=document.getElementById('planstat');st.textContent='保存中…';
 const r=await j('/api/bible',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bible:b})});
 if(!r.ok){st.textContent='错误:'+r.err;return;}
 if(regen){st.textContent='重生成受影响的场…(可能 1 分钟)';const r2=await j('/api/build',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({changed:true})});
   if(r2.ok){await loadFlow();uiAlert('已保存并据改动重生成受影响的场。','完成');}else st.textContent='重生成失败:'+r2.err;}
 else uiAlert('企划已保存。要让正文跟着改，点「保存并重生成受影响场」或顶部「✎改设定」。','已保存');}
async function saveRawBible(){const raw=document.getElementById('rawbible').value;
 const r=await j('/api/bible',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({raw})});
 uiAlert(r.ok?'已保存原始数据':('错误:'+r.err));if(r.ok)renderPlan();}
async function renderDiag(){const p=document.getElementById('pane');p.innerHTML='<div class="muted">诊断中…</div>';
 const d=await j('/api/diagnose');const llm=await j('/api/llm-status');const llmOn=llm.deepseek||llm.openai;
 let h=`<h4 style="color:#7b5ea7;margin:2px 0 8px">流程诊断</h4>`;
 h+=d.runnable?`<div class="diag-ok">✅ 流程通畅：全流程/试玩都能正常跑（${d.scenes} 场，无断点）。</div>`
   :`<div class="diag-bad">⚠ 发现 ${d.breakers} 处会让流程跑不通的硬伤（见下，可一键修复）。</div>`;
 const g={dangling:[],orphan:[],deadend:[],other:[]};
 (d.issues||[]).forEach(i=>{const t=i.problem;
   if(t.includes('跳转目标不存在'))g.dangling.push(i);
   else if(t.includes('孤儿')||t.includes('不可达'))g.orphan.push(i);
   else if(t.includes('无任何出口')||t.includes('死锁'))g.deadend.push(i);
   else g.other.push(i);});
 const blk=(title,arr,act,desc)=>!arr.length?'':`<div style="margin:10px 0"><b>${title}（${arr.length}）</b><div class="muted" style="font-size:12px">${desc}</div>`
   +arr.slice(0,10).map(i=>`<div class="iss ${i.severity}" onclick='openScene("${i.location}")'>${esc(i.location)}：${esc(i.problem)}</div>`).join('')
   +(act?`<button class="ghost" onclick="quickFix('${act}')" style="margin-top:5px">一键修复</button>`:'')+`</div>`;
 h+=blk('断头的跳转',g.dangling,'dangling','有跳转指向不存在的场景——"跑不通"头号原因。一键修复＝删掉这些断头跳转。');
 h+=blk('走不到的孤儿场景',g.orphan,'orphans','从开头走不到这些场景。一键修复＝移除(备份可找回)；或用「地图·连线」接回主线。');
 h+=blk('没有出口的场景',g.deadend,'deadend','非结局却没有下一步。一键修复＝标上结局收尾。');
 h+=blk('其它提示',g.other,'','');
 h+=`<hr style="opacity:.2;margin:12px 0"><h4 style="color:#7b5ea7">智能修复（大模型）</h4>`;
 if(llmOn)h+=`<div class="muted" style="font-size:12px">让大模型分析整张流程图，把断头跳转改到合理目标、把孤儿场景接回主线。</div>
   <label style="display:block;margin:6px 0"><input type="checkbox" id="llmon"> 我已确认，启用大模型自动修复</label>
   <button onclick="llmRepair()" id="brep">🤖 智能修复</button> <span id="repstat" class="muted"></span>`;
 else h+=`<div class="muted">未接入大模型(.keys.env 缺密钥)，智能修复暂未启用。可先用上面的「一键修复」，或接入后再用。</div>`;
 h+=`<hr style="opacity:.2;margin:12px 0"><h4 style="color:#7b5ea7">重复 / 同质检测</h4><div id="repbox" class="muted">检测中…</div>`;
 h+=`<hr style="opacity:.2;margin:12px 0"><h4 style="color:#7b5ea7">层4·全局复检（统筹终审）</h4>`;
 if(llmOn)h+=`<div class="muted" style="font-size:12px">大模型总览全文：找<b>跨场矛盾</b>(信物/称呼/时间线)、核对<b>伏笔埋收</b>、点评节奏。默认只报告(矛盾按建议在「地图」单场重写)。</div>
   <label style="display:block;margin:6px 0"><input type="checkbox" id="poldes"> 顺带文笔润色去重(会改写重复最多的几场·可撤销)</label>
   <button onclick="doPolish()" id="bpol">🔎 全局复检</button> <span id="polstat" class="muted"></span><div id="polbox"></div>`;
 else h+=`<div class="muted">未接入大模型，全局复检暂未启用。</div>`;
 p.innerHTML=h;
 try{const rc=await j('/api/repcheck');let rh='';
   const tics=[...rc.phrases.map(x=>x[0]+'×'+x[1]),...rc.actions.map(x=>x[0]+'×'+x[1])];
   if(tics.length||rc.bgdup.length){
     rh='被用滥的表达：'+tics.slice(0,16).map(s=>`<span class="pill">${esc(s)}</span>`).join(' ');
     if(rc.bgdup.length)rh+='<br><span class="muted" style="font-size:12px">重复场景地点：'+rc.bgdup.map(x=>esc(x[0])+'×'+x[1]).join('、')+'</span>';
     rh+=`<div style="margin-top:8px"><button onclick="doDeslop()" id="bdes">🧹 一键润色去重（改重复最多的几场·可撤销）</button> <span id="desstat" class="muted"></span></div>`;
   }else rh='<div class="diag-ok">✅ 没检测到明显重复/口头禅。</div>';
   document.getElementById('repbox').innerHTML=rh;}catch(e){document.getElementById('repbox').textContent='检测失败';}}
async function doDeslop(){const b=document.getElementById('bdes');b.disabled=true;b.textContent='润色中…(LLM·稍候)';
 const r=await j('/api/deslop',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({max:8})});
 b.disabled=false;b.textContent='🧹 一键润色去重';
 if(r.ok){await loadFlow();renderDiag();await uiAlert('已润色 '+r.changed+' 场，降低重复（可「↶撤销」）。',`去重完成`);}
 else uiAlert(r.err||'失败');}
async function doPolish(){const b=document.getElementById('bpol');b.disabled=true;b.textContent='复检中…(LLM·总览全文·稍候)';
 const des=document.getElementById('poldes').checked;
 const r=await j('/api/polish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({deslop:des})});
 b.disabled=false;b.textContent='🔎 全局复检';
 if(!r.ok){document.getElementById('polstat').textContent=r.err||'失败';return;}
 const rep=r.rep||{};const box=document.getElementById('polbox');
 const cons=rep.contradictions||[],fos=(rep.foreshadows||[]).filter(f=>f.status&&f.status!='ok');
 let h='<div style="margin-top:8px">';
 h+=`<b>跨场矛盾（${cons.length}）</b>`;
 h+=cons.length?cons.map(c=>`<div class="iss major" onclick='openScene("${(c.where||"").split(/[,，]/)[0].trim()}")'><b>[${esc(c.where||'')}]</b> ${esc(c.issue||'')}<br><span class="muted">改：${esc(c.fix||'')}</span></div>`).join(''):'<div class="diag-ok">✅ 未发现跨场矛盾</div>';
 h+=`<b style="display:block;margin-top:8px">伏笔落实问题（${fos.length}）</b>`;
 h+=fos.length?fos.map(f=>`<div class="iss minor">${esc(f.id||'')}（${esc(f.status||'')}）：${esc(f.note||'')}</div>`).join(''):'<div class="diag-ok">✅ 伏笔埋收无缺口</div>';
 if(rep.pacing)h+=`<div class="bal" style="margin-top:8px">🎭 节奏：${esc(rep.pacing)}</div>`;
 if(rep.polish_targets&&rep.polish_targets.length)h+=`<div class="muted" style="margin-top:6px">最该润色：${rep.polish_targets.map(s=>`<span class="pill" onclick='openScene("${esc(s)}")' style="cursor:pointer">${esc(s)}</span>`).join(' ')}</div>`;
 h+='</div>';box.innerHTML=h;
 if(r.deslopped){await loadFlow();}
 document.getElementById('polstat').textContent='报告已存 审稿记录/vn_全局复检.md'+(r.deslopped?'（已润色）':'');}
async function quickFix(action){const r=await j('/api/quickfix',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});
 if(r.ok){await loadFlow();renderDiag();uiAlert('已处理 '+r.fixed+' 处。','修复完成');}else uiAlert(r.err||'失败');}
async function llmRepair(){if(!document.getElementById('llmon').checked){uiAlert('请先勾选"启用大模型自动修复"');return;}
 const b=document.getElementById('brep');b.disabled=true;b.textContent='修复中…';
 const r=await j('/api/repair',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
 b.disabled=false;b.textContent='🤖 智能修复';
 if(r.ok){await loadFlow();renderDiag();uiAlert(r.msg||('已应用 '+r.applied+' 处修复（断头 '+(r.dangling||0)+' / 孤儿 '+(r.orphans||0)+'）'),'智能修复');}else uiAlert(r.err||'失败');}
const CHEAT=`<div class="cheat"><b>对白方言速查</b>（场景正文写法，导出/预览自动渲染）<br><br>
<code>@bg 地点/时段</code> 背景　<code>@bgm 氛围</code> 配乐　<code>@se 音效</code><br>
旁白：直接成行<br>
台词：<code>角色（表情）：台词</code>（全/半角冒号都行）<br>
场景级好感：<code>好感.莱 +10</code>（单独一行，进入即生效）<br>
选择：<br><code>* 选择：放学后去哪</code><br><code>　- 去找莱 -&gt; 好感.莱 +10 -&gt; goto 莱线/01</code><br>
条件跳转：<code>? 好感.莱 &gt;= 80 -&gt; goto 结局/true莱</code><br>
顺序跳转：<code>-&gt; goto 共通线/02</code>　结局终止：<code>@end</code><br><br>
<b>节拍（起承転結）</b>：序(进入)→破(心动)→<b>転(揭秘/反转·心脏)</b>→急(高潮告白)。每场都要让关系值「转」一次。<br><br>
<b>工作流</b>：企划→全流程通读→选弱场→手改/↻重写(可调档·多版)→顾问诊断→校验→导出。</div>`;
function sceneHTML(sc,interactive){let h=`<div style="color:#7b5ea7;font-weight:700;margin-bottom:6px">${sc.route} · ${esc(sc.title)}</div>`;let auto=null;
 const bg=(sc.lines.find(l=>l.t=='dir'&&(l.key||'').toLowerCase()=='bg')||{}).arg;
 if(bg){const pp=bg.split('/');const wx=sc.lines.find(l=>l.t=='dir'&&['天气','weather'].includes((l.key||'').toLowerCase()));
  const w=(wx?wx.arg:(pp[2]||'')).trim();
  h+=`<div class="dir" style="background:#7b5ea71a;border-radius:6px;padding:3px 8px">${pp[0]?'📍'+esc(pp[0].trim()):''} ${pp[1]?'🕐'+esc(pp[1].trim()):''} ${w?'☁ '+esc(w):''}</div>`;}
 sc.lines.forEach(ln=>{
  if(ln.t=='dir')h+=`<div class="dir">〔${ln.key}：${esc(ln.arg)}〕</div>`;
  else if(ln.t=='fx')h+=`<div class="dir">〔${esc(ln.eff)}〕</div>`;
  else if(ln.t=='narr')h+=`<div class="narr">${esc(ln.text)}</div>`;
  else if(ln.t=='say')h+=`<div class="say"><b>${esc(ln.who)}</b>${ln.emo?'（'+esc(ln.emo)+'）':''}：「${esc(ln.text)}」</div>`;
  else if(ln.t=='choice'){h+=`<div class="choice"><div style="font-weight:700">${esc(ln.ref.prompt)}</div>`;
    ln.ref.options.forEach((o,i)=>{h+= interactive?`<button class="opt" onclick='pick("${sc.id}",${i})'>${esc(o.text)}</button>`
      :`<div class="opt" style="background:#0001;color:inherit">▸ ${esc(o.text)} → ${o.goto||'?'}</div>`;});h+=`</div>`;}
  else if(ln.t=='cond'){h+=`<div class="cond">若 ${esc(ln.cond)} → ${ln.goto}</div>`;if(interactive&&auto===null&&evalC(ln.cond))auto=ln.goto;}
  else if(ln.t=='goto'){if(interactive&&auto===null)auto=ln.goto;}
 });
 if(interactive){const hasC=sc.lines.some(l=>l.t=='choice');
  if(sc.isEnd)h+=`<div class="end">— ${esc(sc.title)} · 终 —</div>`;
  else if(!hasC&&auto)h+=`<div class="nx"><button onclick='goP(${JSON.stringify(auto)})'>下一场 → ${auto}</button></div>`;
  else if(!hasC)h+=`<div class="end">⚠ 无出口</div>`;}
 return h;}
function evalC(c){let m=c.match(/(好感|线索|理智|信任|证据|进度|属性)\.([^\s><=]+)\s*(>=|<=|==|>|<)\s*(\d+)/);
 if(m){let v=aff[m[1]+'.'+m[2]]||0,n=+m[4],op=m[3];return op=='>='?v>=n:op=='<='?v<=n:op=='>'?v>n:op=='<'?v<n:v==n;}
 let f=c.match(/flag\.([^\s><=]+)/);return f?!!flags[f[1]]:true;}
function applyFx(arr){(arr||[]).forEach(e=>{let m=e.match(/(好感|线索|理智|信任|证据|进度|属性)\.([^\s+\-]+)\s*([+\-]\s*\d+)/);
 if(m){const k=m[1]+'.'+m[2];aff[k]=(aff[k]||0)+parseInt(m[3].replace(/\s/g,''));return;}
 let f=e.match(/flag\.([^\s=]+)/);if(f)flags[f[1]]=true;});}
function goP(id){if(!FLOW.scenes[id]){document.getElementById('pane').innerHTML=`<div class="end">⚠ 目标不存在：${id}</div>`;return;}
 pcur=id;hist.push(id);seen.add(id);applyFx(FLOW.scenes[id].fx);renderPlay();}
function pick(sid,i){const o=FLOW.scenes[sid].lines.find(l=>l.t=='choice'&&l.ref.options.length).ref.options[i];
 applyFx(o.effects);if(o.goto)goP(o.goto);}
function jumpTo(id){if(!id||!FLOW.scenes[id])return;pcur=id;hist.push('⤷'+id);seen.add(id);applyFx(FLOW.scenes[id].fx);renderPlay();}
function setAff(k,v){aff[k]=parseInt(v)||0;renderPlay();}
function setFlag(k,b){flags[k]=b;renderPlay();}
function collectVars(){const t=JSON.stringify(FLOW.scenes);const a=new Set(),f=new Set();let m;
 const ra=/(好感|线索|理智|信任|证据|进度|属性)\.([^\s"'+\\\-><=]+)/g;while(m=ra.exec(t))a.add(m[1]+'.'+m[2]);
 const rf=/flag\.([^\s"'=><\\]+)/g;while(m=rf.exec(t))f.add(m[1]);return{a:[...a],f:[...f]};}
function reachEnds(from){const sn=new Set(),q=[from],e=[];while(q.length){const id=q.shift();
 if(sn.has(id)||!FLOW.scenes[id])continue;sn.add(id);const s=FLOW.scenes[id];if(s.isEnd)e.push(id);
 (s.edges||[]).forEach(x=>{if(!sn.has(x.to))q.push(x.to);});}return e;}
function debugBar(){const v=collectVars();const ids=FLOW.order;
 const allEnds=ids.filter(i=>FLOW.scenes[i].isEnd);const endsSeen=allEnds.filter(i=>seen.has(i));
 const re=reachEnds(pcur);
 let h='<div class="dbg"><b>调试态</b>（手动设好感/flag、跳任意场测门槛）<br>';
 h+='好感：'+(v.a.map(k=>`${k}<input type="number" value="${aff[k]||0}" onchange="setAff('${k}',this.value)">`).join(' ')||'—');
 if(v.f.length)h+='<br>flag：'+v.f.map(k=>`<label><input type="checkbox" ${flags[k]?'checked':''} onchange="setFlag('${k}',this.checked)">${k}</label>`).join(' ');
 h+=`<br>跳到：<select onchange="jumpTo(this.value);this.value=''"><option value="">选场景…</option>`
  +ids.map(i=>`<option value="${i}">${i} ${esc(FLOW.scenes[i].title)}</option>`).join('')+'</select>';
 h+=`<br><b>覆盖</b>：看过 ${seen.size}/${ids.length} 场　结局 ${endsSeen.length}/${allEnds.length}`
  +`　<span class="muted">从此处可达结局：${re.length?re.join('、'):'—'}</span>`;
 h+='</div>';return h;}
function renderPlay(){const sc=FLOW.scenes[pcur];const a=Object.keys(aff);
 let st='好感：'+(a.length?a.map(k=>`<span class="pill">${k} ${aff[k]}</span>`).join(''):'—');
 document.getElementById('pane').innerHTML=debugBar()
   +`<div style="margin-bottom:8px">${st} <button class="ghost" onclick="playStart()" style="padding:3px 8px">↻从头</button>`
   +` <button class="ghost" onclick="openScene(pcur)" style="padding:3px 8px">编辑本场</button></div>`
   +`<div class="bc">${hist.slice(-7).join(' → ')}</div>`+sceneHTML(sc,true);}
function playStart(){aff={};flags={};hist=[];seen=new Set();goP(FLOW.start);}
// ====== 试玩(ADV)：对话一句一点出现，分歧让玩家选，走进那条线 ======
let P={scene:null,idx:-1,aff:{},status:{},log:[],await:null,choice:null};
function applyP(e){let m=e.match(/(线索|理智|信任|证据|进度|好感|属性)\.([^\s+\-]+)\s*([+\-]\s*\d+)/);
 if(m){const k=m[1]+'.'+m[2];P.aff[k]=(P.aff[k]||0)+parseInt(m[3].replace(/\s/g,''));return;}
 let f=e.match(/flag\.([^\s=]+)/);if(f)P.aff['flag:'+f[1]]=true;}
function evalCondP(c){let m=c.match(/(线索|理智|信任|证据|进度|好感|属性)\.([^\s><=]+)\s*(>=|<=|==|>|<)\s*(\d+)/);
 if(m){let v=P.aff[m[1]+'.'+m[2]]||0,n=+m[4],op=m[3];return op=='>='?v>=n:op=='<='?v<=n:op=='>'?v>n:op=='<'?v<n:v==n;}
 let f=c.match(/flag\.([^\s><=]+)/);return f?!!P.aff['flag:'+f[1]]:true;}
function setStat(key,arg){key=key.toLowerCase();
 if(key=='bg'){const p=arg.split('/');P.status.place=(p[0]||'').trim();P.status.time=(p[1]||'').trim();P.status.weather=(p[2]||'').trim();}
 else if(key=='bgm')P.status.bgm=arg; else if(key=='se'){}
 else if(key=='天气'||key=='weather')P.status.weather=arg;
 else if(key=='时间'||key=='time'||key=='时段')P.status.time=arg;
 else if(key=='地点'||key=='place')P.status.place=arg;}
function playStart2(){P={scene:null,idx:-1,aff:{},status:{},log:[],await:null,choice:null};enterSc(FLOW.start);}
function enterSc(id){const s=FLOW.scenes[id];if(!s){P.await='deadend';renderADV();return;}
 P.scene=id;P.idx=-1;(s.fx||[]).forEach(applyP);advanceADV();}
function advanceADV(){const s=FLOW.scenes[P.scene];if(!s){return;}
 while(true){P.idx++;
  if(P.idx>=s.lines.length){resolveADV(s);return;}
  const ln=s.lines[P.idx];
  if(ln.t=='dir'){setStat(ln.key,ln.arg);continue;}
  if(ln.t=='fx'){applyP(ln.eff);continue;}
  if(ln.t=='goto'||ln.t=='cond'){continue;}
  if(ln.t=='choice'){if(!ln.ref.options.length)continue;P.await='choice';P.choice=ln.ref;renderADV();return;}
  P.log.push(ln);if(P.log.length>60)P.log.shift();renderADV();return;}}
function resolveADV(s){if(s.isEnd){P.await='end';renderADV();return;}
 let nxt=null;for(const l of s.lines){if(l.t=='cond'&&evalCondP(l.cond)){nxt=l.goto;break;}if(l.t=='goto'&&!nxt)nxt=l.goto;}
 if(!nxt&&s.edges.length)nxt=s.edges[0].to;
 if(nxt&&FLOW.scenes[nxt])enterSc(nxt);else{P.await='deadend';renderADV();}}
function pickADV(i){const o=P.choice.options[i];(o.effects||[]).forEach(applyP);P.await=null;P.choice=null;
 if(o.goto&&FLOW.scenes[o.goto])enterSc(o.goto);else{P.await='deadend';renderADV();}}
function clickStage(){if(P.await)return;advanceADV();}
function renderADV(){const p=document.getElementById('pane');const st=P.status||{};
 const bar=[st.place?'📍'+esc(st.place):'',st.time?'🕐'+esc(st.time):'',st.weather?'☁ '+esc(st.weather):'',st.bgm?'🎵'+esc(st.bgm):''].filter(Boolean).join('　')||'（场景）';
 const av=Object.keys(P.aff).filter(k=>!k.startsWith('flag:'));
 const avbar=av.length?('　'+av.map(k=>`<span class="pill">${k} ${P.aff[k]}</span>`).join('')):'';
 let body='';P.log.forEach((ln,i)=>{const now=(i==P.log.length-1)&&!P.await;const cls=now?'advnow':'advlog';
  if(ln.t=='say')body+=`<div class="${cls}"><span class="who">${esc(ln.who)}</span>${ln.emo?'（'+esc(ln.emo)+'）':''}：${esc(ln.text)}</div>`;
  else body+=`<div class="${cls}">${esc(ln.text)}</div>`;});
 let foot='';
 if(P.await=='choice')foot='<div class="choice">'+P.choice.options.map((o,i)=>`<button class="opt" onclick="event.stopPropagation();pickADV(${i})">${esc(o.text)}</button>`).join('')+'</div>';
 else if(P.await=='end')foot=`<div class="end">— ${esc(FLOW.scenes[P.scene].title)} · 完 —<br><button onclick="event.stopPropagation();playStart2()" style="margin-top:6px">↻ 重新试玩</button></div>`;
 else if(P.await=='deadend')foot='<div class="end">⚠ 走到无出口（去校验修）</div>';
 p.innerHTML=`<div id="adv"><div id="advstatus">${bar}${avbar}</div>`
  +`<div id="advscreen" onclick="clickStage()">${body}${foot}</div>`
  +`<div id="advhint">${P.await?'选择/结束':'点画面继续 ▸'}</div></div>`;
 const sc=document.getElementById('advscreen');if(sc)sc.scrollTop=sc.scrollHeight;}
// ====== 交互式地图：拖动节点 / 新建场景 / 连线分支 / 变量 ======
let MPOS={}, MNW=146, MNH=44, _connectSrc=null, _layoutTimer=null, COLLAPSED=new Set(), MZOOM=1, PANX=20, PANY=20, _pinch=false;
function toggleCollapse(r){if(COLLAPSED.has(r))COLLAPSED.delete(r);else COLLAPSED.add(r);drawMap();}
function foldAll(on){COLLAPSED=on?new Set(FLOW.routes):new Set();drawMap();}
async function renderMap(){const p=document.getElementById('pane');if(!FLOW){p.innerHTML='加载中…';return;}
 MPOS=await j('/api/layout');autoLayout(false);   // 缺位置的自动排
 p.innerHTML=`<div id="map"><div id="maptools">
   <button onclick="autoLayout(true)" style="background:#7b5ea7" title="按剧情流向重新排列(加了新分支后点这个)">⤢ 自动重排</button>
   <button onclick="mapAddScene()">＋ 新场景</button>
   <button onclick="toggleConnect()" id="bconn">🔗 连线分支</button>
   <button class="ghost" onclick="mapVars()">𝑥 变量</button>
   <button class="ghost" onclick="foldAll(true)" title="折叠所有路线">⊟ 折叠</button>
   <button class="ghost" onclick="foldAll(false)">⊞ 展开</button>
   <span style="margin-left:auto"></span>
   <button class="ghost" onclick="zoomBy(-1)" title="缩小(滚轮)">－</button>
   <span id="zlbl" class="hint" style="min-width:38px;text-align:center">100%</span>
   <button class="ghost" onclick="zoomBy(1)" title="放大(滚轮)">＋</button>
   <button class="ghost" onclick="zoomFit()" title="缩放到适应窗口">⤡ 适应</button>
   <span class="hint" id="mapwc" style="font-weight:700;color:#7b5ea7"></span>
   <span class="hint" id="maphint">拖空白=平移；滚轮=缩放；点节点=编辑</span>
  </div><div id="mapcanvas"><svg id="mapedges"></svg></div>
  <canvas id="minimap" width="170" height="120" title="小地图：点/拖跳转视野"></canvas></div>`;
 drawMap();attachPan();}
function applyTransform(){const cv=document.getElementById('mapcanvas');if(!cv)return;
 cv.style.transformOrigin='0 0';cv.style.transform=`translate(${PANX}px,${PANY}px) scale(${MZOOM})`;
 const z=document.getElementById('zlbl');if(z)z.textContent=Math.round(MZOOM*100)+'%';drawMinimap();}
function attachPan(){const cv=document.getElementById('mapcanvas'),map=document.getElementById('map');if(!cv||!map)return;
 // 平移：pointer 事件(鼠标+触屏+笔通用)
 map.addEventListener('pointerdown',e=>{if(e.button)return;if(_pinch)return;
   if(e.target.closest('.gnode')||e.target.closest('.rhead')||e.target.closest('#maptools')||e.target.closest('#minimap'))return;
   if(e.target.classList&&e.target.classList.contains('hit'))return;                                  // 点边=删边
   const sx=e.clientX,sy=e.clientY,px=PANX,py=PANY;map.style.cursor='grabbing';e.preventDefault();
   const mv=ev=>{if(_pinch)return;PANX=px+(ev.clientX-sx);PANY=py+(ev.clientY-sy);applyTransform();};
   const up=()=>{document.removeEventListener('pointermove',mv);document.removeEventListener('pointerup',up);map.style.cursor='';};
   document.addEventListener('pointermove',mv);document.addEventListener('pointerup',up);});
 map.addEventListener('wheel',e=>{e.preventDefault();const r=map.getBoundingClientRect();   // 滚轮缩放(以光标为锚)
   const mx=e.clientX-r.left,my=e.clientY-r.top;const cpx=(mx-PANX)/MZOOM,cpy=(my-PANY)/MZOOM;
   MZOOM=Math.max(.2,Math.min(2.5,MZOOM*(e.deltaY<0?1.12:1/1.12)));
   PANX=mx-cpx*MZOOM;PANY=my-cpy*MZOOM;applyTransform();},{passive:false});
 // 触屏双指捏合缩放(以两指中点为锚)
 let _pd=0;
 map.addEventListener('touchmove',e=>{if(e.touches.length!=2)return;e.preventDefault();_pinch=true;
   const a=e.touches[0],b=e.touches[1];const dist=Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY);
   if(_pd){const r=map.getBoundingClientRect();const mx=(a.clientX+b.clientX)/2-r.left,my=(a.clientY+b.clientY)/2-r.top;
     const cpx=(mx-PANX)/MZOOM,cpy=(my-PANY)/MZOOM;MZOOM=Math.max(.2,Math.min(2.5,MZOOM*dist/_pd));
     PANX=mx-cpx*MZOOM;PANY=my-cpy*MZOOM;applyTransform();}
   _pd=dist;},{passive:false});
 map.addEventListener('touchend',e=>{if(e.touches.length<2){_pd=0;setTimeout(()=>{_pinch=false;},120);}});
 const mm=document.getElementById('minimap');if(mm){let dn=false;
   mm.addEventListener('pointerdown',e=>{dn=true;minimapJump(e);e.preventDefault();e.stopPropagation();});
   document.addEventListener('pointermove',e=>{if(dn)minimapJump(e);});
   document.addEventListener('pointerup',()=>{dn=false;});}}
function computeLayered(){
 // 按剧情推进深度分层：起点在最左，结局自动靠右；同层按路线+ID堆叠。新分支自动归层。
 const start=FLOW.start;const depth={};FLOW.order.forEach(id=>depth[id]=0);
 // 最长路径松弛（DAG），带迭代上限防环
 for(let it=0;it<FLOW.order.length+2;it++){let ch=false;
   FLOW.order.forEach(id=>{(FLOW.scenes[id].edges||[]).forEach(e=>{
     if(FLOW.scenes[e.to]&&depth[e.to]<depth[id]+1){depth[e.to]=depth[id]+1;ch=true;}});});
   if(!ch)break;}
 // 结局至少不比指向它的浅；孤儿(无入边且非起点)单独靠左
 const byd={};FLOW.order.forEach(id=>{(byd[depth[id]]=byd[depth[id]]||[]).push(id);});
 const COLW=215,ROWH=66,PADX=24,PADY=46;const pos={};
 Object.keys(byd).map(Number).sort((a,b)=>a-b).forEach(d=>{
   byd[d].sort((a,b)=>{const ka=FLOW.scenes[a].route+'/'+a,kb=FLOW.scenes[b].route+'/'+b;return ka<kb?-1:1;})
     .forEach((id,ri)=>{pos[id]={x:PADX+d*COLW,y:PADY+ri*ROWH};});});
 return pos;}
function autoLayout(force){const pos=computeLayered();
 FLOW.order.forEach(id=>{if(force||!MPOS[id])MPOS[id]=pos[id]||{x:24,y:46};});
 if(force){saveLayout();if(document.getElementById('mapcanvas'))drawMap();}}
function drawMap(){const cv=document.getElementById('mapcanvas');if(!cv)return;
 let maxX=0,maxY=0;Object.values(MPOS).forEach(q=>{maxX=Math.max(maxX,q.x);maxY=Math.max(maxY,q.y);});
 const W=maxX+MNW+200,H=maxY+MNH+200;   // 留富余空白，配合自由平移
 cv.style.width=W+'px';cv.style.height=H+'px';cv._W=W;cv._H=H;
 // 路线标题
 const heads={};FLOW.routes.forEach(r=>{let mx=1e9;FLOW.order.forEach(id=>{if(FLOW.scenes[id].route==r&&MPOS[id])mx=Math.min(mx,MPOS[id].x);});if(mx<1e9)heads[r]=mx;});
 // 边
 const svg=document.getElementById('mapedges');svg.setAttribute('width',cv.style.width);svg.setAttribute('height',cv.style.height);
 svg.innerHTML=MAPDEFS+edgePaths();
 // 节点（HTML，可拖）
 cv.querySelectorAll('.gnode,.rhead').forEach(n=>n.remove());
 const _ws=wordStats();const _mw=document.getElementById('mapwc');
 if(_mw)_mw.textContent=`📊 全剧 ${fmtW(_ws.total)}字 · 约 ${hoursLabel(_ws.total)}`;
 const rcount={};FLOW.order.forEach(id=>{const r=FLOW.scenes[id].route;rcount[r]=(rcount[r]||0)+1;});
 Object.entries(heads).forEach(([r,x])=>{const h=document.createElement('div');h.className='rhead';const col=COLLAPSED.has(r);
   const rw=_ws.by[r]||0;
   h.textContent=(col?'▸ ':'▾ ')+labelRoute(r)+`（${rcount[r]||0}场·${fmtW(rw)}字·${hoursLabel(rw)}`+(col?'·已折叠）':'）');
   h.style.cssText=`position:absolute;left:${x}px;top:20px;font-size:12px;font-weight:700;color:#7b5ea7;cursor:pointer`;
   h.onclick=()=>toggleCollapse(r);cv.appendChild(h);});
 FLOW.order.forEach(id=>{const a=MPOS[id];if(!a)return;const s=FLOW.scenes[id];if(COLLAPSED.has(s.route))return;
   const hasC=s.lines.some(l=>l.t=='choice'&&l.ref.options.length);
   const d=document.createElement('div');d.className='gnode'+(s.isEnd?' end':(hasC?' choice':''))+(WEAK.includes(id)?' weak':'');
   d.style.left=a.x+'px';d.style.top=a.y+'px';d.dataset.id=id;
   d.innerHTML=`<div class="t">${esc(s.title.slice(0,10))}${hasC?' ◆':''}</div><div class="i">${esc(id)}</div><span class="gx" title="删除场景">✕</span><span class="port" title="拖我到目标场景=快速连一条顺序跳转(免弹窗)"></span>`;
   nodeDrag(d,id);
   d.querySelector('.gx').addEventListener('pointerdown',ev=>{ev.stopPropagation();ev.preventDefault();delScene(id);});
   d.querySelector('.port').addEventListener('pointerdown',ev=>{ev.stopPropagation();ev.preventDefault();startPortDrag(id,ev);});
   cv.appendChild(d);});
 applyTransform();}
function drawMinimap(){const mm=document.getElementById('minimap'),cv=document.getElementById('mapcanvas'),map=document.getElementById('map');
 if(!mm||!cv||!cv.getContext&&!mm.getContext)return;const ctx=mm.getContext('2d');if(!ctx)return;
 const W=cv._W||1,H=cv._H||1,mw=mm.width,mh=mm.height;const s=Math.min(mw/W,mh/H);
 ctx.clearRect(0,0,mw,mh);ctx.fillStyle='rgba(123,94,167,.10)';ctx.fillRect(0,0,W*s,H*s);
 FLOW.order.forEach(id=>{const a=MPOS[id];if(!a||COLLAPSED.has(FLOW.scenes[id].route))return;const s2=FLOW.scenes[id];
   ctx.fillStyle=s2.isEnd?'#c0392b':(WEAK&&WEAK.includes(id)?'#e67e22':'#7b5ea7');
   ctx.fillRect(a.x*s,a.y*s,Math.max(2,MNW*s),Math.max(2,MNH*s));});
 // 视野框（画布坐标 → 由 PAN/ZOOM 反推可见区域）
 ctx.strokeStyle='#e67e22';ctx.lineWidth=1.5;
 const vx=(-PANX/MZOOM)*s,vy=(-PANY/MZOOM)*s,vw=(map.clientWidth/MZOOM)*s,vh=(map.clientHeight/MZOOM)*s;
 ctx.strokeRect(vx,vy,vw,vh);mm._s=s;}
function minimapJump(e){const mm=document.getElementById('minimap'),map=document.getElementById('map');const s=mm._s||1;
 const r=mm.getBoundingClientRect();const cx=(e.clientX-r.left)/s,cy=(e.clientY-r.top)/s;
 PANX=map.clientWidth/2-cx*MZOOM;PANY=map.clientHeight/2-cy*MZOOM;applyTransform();}
function zoomBy(dir){const map=document.getElementById('map');const mx=map.clientWidth/2,my=map.clientHeight/2;
 const cpx=(mx-PANX)/MZOOM,cpy=(my-PANY)/MZOOM;MZOOM=Math.max(.2,Math.min(2.5,MZOOM*(dir>0?1.2:1/1.2)));
 PANX=mx-cpx*MZOOM;PANY=my-cpy*MZOOM;applyTransform();}
function zoomFit(){const map=document.getElementById('map'),cv=document.getElementById('mapcanvas');if(!cv)return;
 let maxX=0,maxY=0;Object.values(MPOS).forEach(q=>{maxX=Math.max(maxX,q.x);maxY=Math.max(maxY,q.y);});
 const W=maxX+MNW+40,H=maxY+MNH+40;
 MZOOM=Math.max(.2,Math.min(1.2,Math.min((map.clientWidth-30)/W,(map.clientHeight-30)/H)));
 PANX=15;PANY=15;applyTransform();}
function startPortDrag(src,ev){const cv=document.getElementById('mapcanvas'),svg=document.getElementById('mapedges');
 const a=MPOS[src];const x1=a.x+MNW,y1=a.y+MNH/2;
 const tmp=document.createElementNS('http://www.w3.org/2000/svg','path');
 tmp.setAttribute('stroke','#e67e22');tmp.setAttribute('stroke-width','2');tmp.setAttribute('fill','none');tmp.setAttribute('stroke-dasharray','5 4');svg.appendChild(tmp);
 const mv=e=>{const r=cv.getBoundingClientRect();const x2=(e.clientX-r.left)/MZOOM,y2=(e.clientY-r.top)/MZOOM;tmp.setAttribute('d',`M${x1},${y1} L${x2},${y2}`);};
 const up=e=>{document.removeEventListener('pointermove',mv);document.removeEventListener('pointerup',up);tmp.remove();
   const el=document.elementFromPoint(e.clientX,e.clientY);const node=el&&el.closest?el.closest('.gnode'):null;
   if(node&&node.dataset.id&&node.dataset.id!=src)addEdgeQuick(src,node.dataset.id);};
 document.addEventListener('pointermove',mv);document.addEventListener('pointerup',up);}
async function addEdgeQuick(src,tgt){const d=await j('/api/scene?id='+encodeURIComponent(src));let raw=(d.raw||'').replace(/\s+$/,'');
 raw+=`\n\n-> goto ${tgt}`;
 const r=await j('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:src,raw})});
 if(r.ok){await loadFlow();renderMap();}else uiAlert(r.err||'连接失败');}
function nodeDrag(d,id){let sx,sy,ox,oy,moved;
 d.addEventListener('pointerdown',e=>{if(e.button)return;e.preventDefault();
   if(_connectSrc!==null){pickConnect(id);return;}
   sx=e.clientX;sy=e.clientY;ox=MPOS[id].x;oy=MPOS[id].y;moved=false;
   const mv=ev=>{const dx=(ev.clientX-sx)/MZOOM,dy=(ev.clientY-sy)/MZOOM;if(Math.abs(dx)+Math.abs(dy)>3)moved=true;
     MPOS[id]={x:Math.max(0,ox+dx),y:Math.max(0,oy+dy)};d.style.left=MPOS[id].x+'px';d.style.top=MPOS[id].y+'px';drawEdgesOnly();};
   const up=()=>{document.removeEventListener('pointermove',mv);document.removeEventListener('pointerup',up);
     if(moved){saveLayout();}else{openScene(id);}};
   document.addEventListener('pointermove',mv);document.addEventListener('pointerup',up);});}
const MAPDEFS='<defs><marker id="arr" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L7,3 L0,6 z" fill="#999"/></marker></defs>';
function edgePaths(){const ec={choice:'#7b5ea7',cond:'#2980b9',seq:'#999'};let paths='';
 FLOW.order.forEach(id=>{const a=MPOS[id];if(!a||COLLAPSED.has(FLOW.scenes[id].route))return;(FLOW.scenes[id].edges||[]).forEach(e=>{const b=MPOS[e.to];if(!b||!FLOW.scenes[e.to]||COLLAPSED.has(FLOW.scenes[e.to].route))return;
   const x1=a.x+MNW,y1=a.y+MNH/2,x2=b.x,y2=b.y+MNH/2,mx=(x1+x2)/2;
   const d=`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
   paths+=`<path class="hit" d="${d}" fill="none" stroke="transparent" stroke-width="12" onclick="delEdgeClick('${id}','${e.to}','${e.via}')"><title>点击删除连线 ${esc(id)} → ${esc(e.to)}</title></path>`
    +`<path class="vis" d="${d}" fill="none" stroke="${ec[e.via]||'#999'}" stroke-width="1.6" opacity=".75" marker-end="url(#arr)"/>`;});});
 return paths;}
async function delEdgeClick(src,to,via){if(!(await uiConfirm(`删除这条连线？\n${src} → ${to}（${via=='choice'?'选择':via=='cond'?'条件':'顺序'}）`,'删除连线',true)))return;
 const r=await j('/api/deledge',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({src,to,via})});
 if(r.ok){await loadFlow();renderMap();}else uiAlert(r.err||'删除失败');}
async function delScene(id){if(!(await uiConfirm(`删除场景「${id}」？\n（文件移入 剧本/.backup 备份，可找回；指向它的连线请手动清理）`,'删除场景',true)))return;
 const r=await j('/api/delscene',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
 if(r.ok){delete MPOS[id];saveLayout();if(cur==id){cur=null;document.getElementById('ed').value='';}await loadFlow();renderMap();}else uiAlert(r.err||'删除失败');}
function drawEdgesOnly(){const svg=document.getElementById('mapedges');if(svg)svg.innerHTML=MAPDEFS+edgePaths();}
function saveLayout(){clearTimeout(_layoutTimer);_layoutTimer=setTimeout(()=>{
 j('/api/layout',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pos:MPOS})});},400);}
function toggleConnect(){const b=document.getElementById('bconn');
 if(_connectSrc===null){_connectSrc='';b.textContent='🔗 连线中：点起点…';b.style.background='#e67e22';
   document.getElementById('maphint').textContent='点【起点】场景，再点【目标】场景，建立一条分支';}
 else{_connectSrc=null;b.textContent='🔗 连线分支';b.style.background='';document.querySelectorAll('.gnode').forEach(n=>n.classList.remove('src'));
   document.getElementById('maphint').textContent='拖动节点排版(自动保存)；点节点=编辑；连线=建分支';}}
function pickConnect(id){if(_connectSrc===''){_connectSrc=id;
   document.querySelectorAll('.gnode').forEach(n=>n.classList.toggle('src',n.dataset.id==id));
   document.getElementById('maphint').textContent='起点='+id+'，现在点【目标】场景';return;}
 const src=_connectSrc,tgt=id;toggleConnect();addEdge(src,tgt);}
async function addEdge(src,tgt){
 const f=await uiPrompt(`连线：${src} → ${tgt}`,[
   {key:'kind',label:'连接类型',type:'select',value:'choice',options:[{value:'choice',label:'选择分支(玩家选)'},{value:'seq',label:'顺序跳转(直接到下一场)'},{value:'cond',label:'条件跳转(满足变量才走)'}]},
   {key:'opt',label:'选项文本（选择分支用）',value:'新的选择',ph:'如：陪她回家'},
   {key:'eff',label:'即时效果（可空，如 好感.莱 +10）',value:''},
   {key:'cond',label:'条件（条件跳转用，如 好感.莱 >= 80）',value:'好感.X >= 50'}],'建立连线');
 if(!f)return;
 const d=await j('/api/scene?id='+encodeURIComponent(src));let raw=(d.raw||'').replace(/\s+$/,'');
 if(f.kind=='cond'){if(!f.cond)return;raw+=`\n\n? ${f.cond} -> goto ${tgt}`;}
 else if(f.kind=='choice'){const line=`  - ${f.opt||'新的选择'}${f.eff?(' -> '+f.eff):''} -> goto ${tgt}`;
   if(/\n\*\s/.test('\n'+raw))raw+='\n'+line; else raw+=`\n\n* 选择\n`+line;}
 else raw+=`\n\n-> goto ${tgt}`;
 const r=await j('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:src,raw})});
 if(r.ok){await loadFlow();renderMap();}else uiAlert(r.err||'连接失败');}
async function mapAddScene(){
 const routes=[...new Set(FLOW.routes)];
 const f=await uiPrompt('新建场景',[
   {key:'route',label:'路线（已有或新填）',value:routes[0]||'共通线',ph:'共通线 / 莱线 / 序章 / 调查 / 结局…'},
   {key:'id',label:'场景编号或名',value:'',ph:'如 03 / 真相'},
   {key:'title',label:'场景标题',value:'',ph:'如 雨夜的告白'}],'创建');
 if(!f||!f.route||!f.id)return;
 const id=f.route+'/'+f.id;
 if(FLOW.scenes[id]){uiAlert('已存在该场景ID：'+id);return;}
 const raw=`---\n场景: ${id}\n标题: ${f.title||f.id}\n路线: ${f.route}\n---\n\n@bg 新场景/时段/天气\n\n（在此写正文；用「连线分支」把它接进流程）\n`;
 const r=await j('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,raw,title:f.title})});
 if(r.ok){MPOS[id]={x:40,y:40};saveLayout();await loadFlow();renderMap();openScene(id);}else uiAlert(r.err||'新建失败');}
function listVars(){const t=JSON.stringify(FLOW.scenes);const set=new Set(),fl=new Set();let m;
 const ra=/(好感|线索|理智|信任|证据|进度|属性)\.([^\s"'+\\\-><=]+)/g;while(m=ra.exec(t))set.add(m[1]+'.'+m[2]);
 const rf=/flag\.([^\s"'=><\\]+)/g;while(m=rf.exec(t))fl.add('flag.'+m[1]);
 return {nums:[...set],flags:[...fl]};}
function mapVars(){const v=listVars();const b=document.getElementById('modalbox');
 const row=name=>`<div class="acard" style="display:flex;align-items:center;gap:8px">
   <span class="pill" style="flex:1">${esc(name)}</span>
   <button class="ghost" onclick='varRename("${name}")'>重命名</button>
   <button class="danger" onclick='varRemove("${name}")'>删除引用</button></div>`;
 b.innerHTML=`<h3>变量管理</h3>
  <div class="mfield"><label>数值变量（${v.nums.length}）</label>${v.nums.map(row).join('')||'<span class="muted">无</span>'}</div>
  <div class="mfield"><label>flag 开关（${v.flags.length}）</label>${v.flags.map(row).join('')||'<span class="muted">无</span>'}</div>
  <div class="mmsg" style="font-size:12px;color:#888">新增变量＝直接在场景/选项写效果：<code>好感.新角色 +10</code>、<code>flag.钥匙 = true</code>、<code>? 属性.学识>=60 -> goto …</code>。改动可用顶部「↶撤销」。</div>
  <div class="mbtns"><button id="_ok">关闭</button></div>`;
 document.getElementById('modal').style.display='flex';b.querySelector('#_ok').onclick=closeModal;}
async function varRename(old){const f=await uiPrompt('重命名变量（改所有引用）',[{key:'n',label:'新名字（含前缀，如 好感.阿莱 / flag.新钥匙）',value:old}],'重命名');
 if(!f||!f.n||f.n==old)return;
 const r=await j('/api/varop',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op:'rename',old,new:f.n})});
 if(r.ok){await loadFlow();await uiAlert(`已把 ${old} → ${f.n}（${r.count} 处）。`,'重命名');mapVars();}else uiAlert(r.err||'失败');}
async function varRemove(old){if(!(await uiConfirm(`删除变量「${old}」的所有引用？\n· 独立效果行会被删\n· 引用它的条件分支会被删\n· 选项里的该效果会被剥掉\n（可用「↶撤销」恢复）`,'删除变量引用',true)))return;
 const r=await j('/api/varop',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op:'remove',old})});
 if(r.ok){await loadFlow();await uiAlert(`已移除 ${old} 的 ${r.count} 处引用。`,'完成');mapVars();}else uiAlert(r.err||'失败');}
function affNum(str,h){let t=0,m;const r=/好感\.([^\s+\-]+)\s*([+\-]\d+)/g;while(m=r.exec(str)){if(m[1]==h)t+=parseInt(m[2]);}return t;}
function renderStats(){const p=document.getElementById('pane');if(!FLOW){p.innerHTML='加载中…';return;}
 const CPM=300;let total=0;let rows='';const byc={};
 FLOW.order.forEach(id=>{const s=FLOW.scenes[id];(byc[s.route]=byc[s.route]||[]).push(s);});
 FLOW.routes.forEach(r=>{let w=0;(byc[r]||[]).forEach(s=>{s.lines.forEach(l=>{if(l.t=='say')w+=(l.text||'').length+(l.who||'').length;if(l.t=='narr')w+=(l.text||'').length;});});
   total+=w;rows+=`<div class="statrow"><span>${esc(r)}（${(byc[r]||[]).length} 场）</span><span>${w} 字 · ~${Math.max(1,Math.round(w/CPM))} 分</span></div>`;});
 let h=`<div class="statrow"><b>全本</b><b>${total} 字 · ~${Math.max(1,Math.round(total/CPM))} 分钟</b></div>`+rows;
 // 平衡盘：每条女主线
 h+='<h4 style="color:#7b5ea7;margin:12px 0 4px">好感平衡盘</h4>';
 const heroines=FLOW.routes.filter(r=>r.endsWith('线')&&r!='共通线').map(r=>r.slice(0,-1));
 // 共通线分歧给的好感
 const branch={};(byc['共通线']||[]).forEach(s=>s.lines.forEach(l=>{if(l.t=='choice')l.ref.options.forEach(o=>{const tgt=(o.goto||'');heroines.forEach(hn=>{if(tgt.indexOf(hn+'线')==0||tgt.indexOf(hn+'线')>-1)branch[hn]=(branch[hn]||0)+affNum((o.effects||[]).join(' '),hn);});});}));
 heroines.forEach(hn=>{const rs=byc[hn+'线']||[];let fixed=branch[hn]||0,cmax=0,cmin=0;let thr=[];
   rs.forEach(s=>{(s.fx||[]).forEach(e=>fixed+=affNum(e,hn));
     s.lines.forEach(l=>{if(l.t=='choice'&&l.ref.options.length){const vals=l.ref.options.map(o=>affNum((o.effects||[]).join(' '),hn));cmax+=Math.max(...vals);cmin+=Math.min(...vals);}
       if(l.t=='cond'){const m=l.cond.replace(/\s/g,'').match(/好感\.([^>=<]+)>=(\d+)/);if(m&&m[1]==hn)thr.push(parseInt(m[2]));}});});
   thr.sort((a,b)=>b-a);const tT=thr[0],gT=thr[1];const mx=fixed+cmax,mn=fixed+cmin;
   let msgs=[];let ok=true;
   if(tT!=null){if(mx<tT){msgs.push('⚠ True 达不到（上限'+mx+'<阈'+tT+'）');ok=false;}else if(mn>=tT){msgs.push('⚠ True 太易（下限'+mn+'≥阈'+tT+'）');ok=false;}else msgs.push('True 阈'+tT+'（'+mn+'~'+mx+'，需选对）');}
   if(gT!=null)msgs.push('Good 阈'+gT);
   h+=`<div class="bal ${ok?'ok':'warn'}"><b>${hn}线</b>：好感区间 ${mn} ~ ${mx}　${msgs.join('；')}</div>`;});
 // flag set↔check
 p.innerHTML=h;}
function esc(s){return (s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
document.getElementById('ed').addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key=='s'){e.preventDefault();save();}});
document.getElementById('ed').addEventListener('input',scheduleAutosave);   // 实时编辑→自动保存到本地
// ====== 右侧分区可拖动 ======
(function(){const sp=document.getElementById('splitR'),right=document.getElementById('right');let drag=false;
 sp.addEventListener('pointerdown',e=>{drag=true;document.body.style.userSelect='none';e.preventDefault();});
 window.addEventListener('pointermove',e=>{if(!drag)return;let w=window.innerWidth-e.clientX;w=Math.max(240,Math.min(w,window.innerWidth-300));right.style.width=w+'px';});
 window.addEventListener('pointerup',()=>{drag=false;document.body.style.userSelect='';});})();
// ====== 新建/向导 ======
let META=null;
async function loadMeta(){META=await j('/api/meta');
 const ts=document.getElementById('su_type');ts.innerHTML=Object.keys(META.gametypes).map(k=>`<option value="${k}">${k}　${esc(META.gametypes[k])}</option>`).join('');
 const ss=document.getElementById('su_setting');ss.innerHTML=META.settings.map(s=>`<option ${s==META.default_setting?'selected':''}>${s}</option>`).join('');}
async function openSetup(edit){if(!META)await loadMeta();window._edit=!!edit;
 const box=document.getElementById('setup');
 document.getElementById('su_h2').textContent=edit?'改设定 · 据改动重生成':'新建剧本 · 企划向导';
 document.getElementById('su_hint').textContent=edit?'改类型/背景/角色/设定后，「应用改动」只会重生成受影响的场，你手改过的其它场保留。':'选好类型/背景/规模与角色，先出企划蓝图(可审可改)，再落地正文。';
 document.getElementById('su_projrow').style.display=edit?'none':'block';
 document.getElementById('bfull').textContent=edit?'应用改动·重生成受影响场':'直接生成全本';
 document.getElementById('rostbody').innerHTML='';document.getElementById('namepool').innerHTML='';
 if(edit){await prefillFromBible();}else{addRow();}
 box.style.display='block';}
function closeSetup(){document.getElementById('setup').style.display='none';}
async function prefillFromBible(){const d=await j('/api/bible');if(!d.exists){addRow();return;}
 let b;try{b=JSON.parse(d.raw);}catch(e){addRow();return;}const m=b._meta||{};
 document.getElementById('su_type').value=m.gametype||'galgame恋爱';
 if(m.setting)document.getElementById('su_setting').value=m.setting;
 document.getElementById('su_title').value=m.title||'';
 document.getElementById('su_premise').value=b.concept||b.theme||'';
 if(m.common)document.getElementById('su_common').value=m.common;
 if(m.per_route)document.getElementById('su_per').value=m.per_route;
 if(m.endings)document.getElementById('su_end').value=m.endings;
 const p=b.protagonist||{};if(p.name)addRow(p.name,'',' ',p.desc||'','主角');
 (b.heroines||[]).forEach(h=>addRow(h.name,'',' ',h.archetype||'','女主'));
 (b.suspects||[]).forEach(s=>addRow(s.name,'',' ',s.motive||'','嫌疑人'));
 (b.companions||[]).forEach(c=>addRow(c.name,'',' ','','同伴'));
 if(!document.getElementById('rostbody').children.length)addRow();}
function addRow(name,gender,age,occ,role,notes){const tb=document.getElementById('rostbody');const tr=document.createElement('tr');
 const sel=g=>['女','男'].map(x=>`<option ${g==x?'selected':''}>${x}</option>`).join('');
 tr.innerHTML=`<td><input value="${esc(name||'')}" placeholder="姓名"></td>
  <td><select><option value="">—</option>${sel(gender)}</select></td>
  <td><input type="number" style="width:54px" value="${esc((age||'').toString().trim())}" placeholder="年龄"></td>
  <td><input value="${esc(occ||'')}" placeholder="职业"></td>
  <td><input value="${esc(role||'')}" placeholder="主角/女主/嫌疑人…"></td>
  <td><input value="${esc(notes||'')}" placeholder="性格/背景补充"></td>
  <td><button class="ghost" onclick="this.closest('tr').remove()">✕</button></td>`;
 tb.appendChild(tr);}
function collectCast(){return [...document.querySelectorAll('#rostbody tr')].map(tr=>{const c=tr.querySelectorAll('input,select');
 return {name:c[0].value.trim(),gender:c[1].value,age:c[2].value,occupation:c[3].value.trim(),role:c[4].value.trim(),notes:c[5].value.trim()};}).filter(x=>x.name);}
async function batchNames(){const b=document.getElementById('bnames');b.disabled=true;b.textContent='起名中…';
 const r=await j('/api/names',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
   n:+document.getElementById('su_nn').value,gender:document.getElementById('su_ng').value,
   gametype:document.getElementById('su_type').value,setting:document.getElementById('su_setting').value,
   premise:document.getElementById('su_premise').value})});
 b.disabled=false;b.textContent='🎲 批量随机起名';
 if(!r.ok){document.getElementById('su_stat').textContent='起名失败:'+r.err;return;}
 const pool=document.getElementById('namepool');
 pool.innerHTML='<span class="muted" style="font-size:12px">点名字加入角色表，或</span> <span class="chip" onclick="r_addAll()">全部加入</span> '
  +r.names.map(n=>`<span class="chip" onclick="addRow('${n.replace(/'/g,"")}')">${esc(n)}</span>`).join('');
 window._pool=r.names;}
function r_addAll(){(window._pool||[]).forEach(n=>addRow(n));}
async function createPlan(full){const prem=document.getElementById('su_premise').value.trim();
 if(!prem){uiAlert('请先填一句话设定');return;}
 const bp=document.getElementById('bplan'),bf=document.getElementById('bfull'),st=document.getElementById('su_stat');
 const edit=window._edit;bp.disabled=bf.disabled=true;
 // 新建模式且填了项目名 → 先建项目并切过去（每本一个独立项目）
 const proj=(document.getElementById('su_proj').value||'').trim();
 if(!edit&&proj){st.textContent='新建项目中…';
   const rn=await j('/api/newproject',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:proj})});
   if(!rn.ok){bp.disabled=bf.disabled=false;st.textContent='建项目失败:'+rn.err;return;}}
 const body={premise:prem,gametype:document.getElementById('su_type').value,setting:document.getElementById('su_setting').value,
  title:document.getElementById('su_title').value.trim(),common:+document.getElementById('su_common').value,
  per_route:+document.getElementById('su_per').value,endings:document.getElementById('su_end').value,
  length:document.getElementById('su_len').value,cast:collectCast()};
 st.textContent='生成企划中…(约 10-30 秒)';
 const r=await j('/api/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(!r.ok){bp.disabled=bf.disabled=false;st.textContent='失败:'+r.err;return;}
 if(!full){bp.disabled=bf.disabled=false;closeSetup();await reInit();tab='plan';markTab();renderPlan();
   uiAlert('企划已生成。在「企划」标签审/改，满意后回向导落地正文。','完成');return;}
 st.textContent=edit?'企划已更新，重生成受影响的场…':'企划完成，正在生成全部正文…(约 1-2 分钟)';
 const r2=await j('/api/build',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({changed:edit})});
 bp.disabled=bf.disabled=false;
 if(r2.ok){closeSetup();await reInit();tab='map';markTab();renderMap();
   uiAlert(edit?'已据改动重生成受影响的场（未受影响的场保留）。':'全本已生成！已切到「地图」看结构，「试玩」可跑一遍。','完成');}
 else st.textContent='正文生成失败:'+r2.err;}
// ====== 多项目切换 ======
async function toggleProjects(){const el=document.getElementById('projlist');
 if(el.style.display=='block'){el.style.display='none';return;}
 const d=await j('/api/projects');
 let h=d.projects.map(p=>{const pp=p.path.replace(/\\/g,'/');
   return `<a class="${p.current?'cur':''}" style="display:flex;align-items:center;justify-content:space-between;gap:6px">
     <span onclick='switchProj("${pp}")' style="flex:1">${esc(p.title)} <small>· ${esc(p.gametype||'?')} · ${p.scenes}场</small></span>
     <span title="删除项目" onclick='delProject("${pp}","${esc(p.title)}")' style="color:#e88;cursor:pointer;padding:0 4px">🗑</span></a>`;}).join('')||'<a class="muted">（无其它项目）</a>';
 h+=`<div class="np"><a onclick="document.getElementById('projlist').style.display='none';openSetup(false)">＋ 新建项目（向导）</a>
   <a onclick="document.getElementById('projlist').style.display='none';openImport()">📥 导入剧本（贴/传自己的文本，AI 转可试玩）</a>
   <a onclick="document.getElementById('projlist').style.display='none';openMerge()">🔗 拼接项目（多本串成一个大剧本）</a>
   <a onclick="document.getElementById('projlist').style.display='none';openTrash()">♻ 回收站（找回删除的项目/场景）</a></div>`;
 el.innerHTML=h;el.style.display='block';}
async function openMerge(){const d=await j('/api/projects');const b=document.getElementById('modalbox');
 const rows=d.projects.filter(p=>p.scenes>0).map((p,i)=>`<label class="acard" style="display:flex;align-items:center;gap:8px;cursor:pointer">
   <input type="checkbox" class="mgchk" data-path="${p.path.replace(/\\/g,'/')}" data-i="${i}">
   <span style="flex:1">${esc(p.title)} <small class="muted">· ${esc(p.gametype||'?')} · ${p.scenes}场</small></span></label>`).join('')||'<span class="muted">没有可拼接的项目（至少要 2 个有场景的）</span>';
 b.innerHTML=`<h3>🔗 拼接项目</h3>
  <div class="mmsg" style="font-size:12px;color:#888">把多本剧本按顺序串成一个大剧本：各本场景加「卷N-」前缀防冲突，前一本的结局自动接到下一本开头，组成一条能连续走数小时的长剧本。<br>勾选顺序＝卷序（先勾＝卷1）。原项目不动，输出为新项目。</div>
  <div class="mfield"><label>选要拼接的项目（≥2，按勾选先后排卷）</label>${rows}</div>
  <div class="mfield"><label>拼接后书名 *</label><input id="mg_title" placeholder="如：群星合卷"></div>
  <div class="mbtns"><span id="mg_stat" class="muted" style="margin-right:auto"></span><button class="ghost" onclick="closeModal()">取消</button><button onclick="doMerge()" id="bmg">拼接并切过去</button></div>`;
 document.getElementById('modal').style.display='flex';
 b.querySelectorAll('.mgchk').forEach(c=>c.addEventListener('change',()=>{c.dataset.ord=c.checked?String(Date.now()+ +c.dataset.i):'';}));}
async function doMerge(){const b=document.getElementById('modalbox');
 const chk=[...b.querySelectorAll('.mgchk:checked')].sort((a,c)=>(+a.dataset.ord)-(+c.dataset.ord));
 const paths=chk.map(c=>c.dataset.path);const title=document.getElementById('mg_title').value.trim();
 if(paths.length<2){uiAlert('至少勾选 2 个项目');return;}
 if(!title){uiAlert('请填拼接后书名');return;}
 const bb=document.getElementById('bmg');bb.disabled=true;const st=document.getElementById('mg_stat');st.textContent='拼接中…';
 const r=await j('/api/merge',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({paths,title})});
 bb.disabled=false;
 if(!r.ok){st.textContent='失败:'+r.err;return;}
 closeModal();await reInit();tab='map';markTab();renderMap();
 await uiAlert(`已拼成《${esc(r.title)}》共 ${r.scenes} 场，并切到该项目。用「地图」看卷间衔接，「校验/试玩」走一遍。`,'拼接完成');}
function openImport(){const b=document.getElementById('modalbox');
 b.innerHTML=`<h3>📥 导入剧本</h3>
  <div class="mmsg" style="font-size:12px;color:#888">把你在别处写好/拼接好的故事粘贴或上传进来，AI 自动转成可试玩的对白格式。<br>
   多段之间用一行 <code>===</code>（或 <code>## 标题</code> / <code>第N章</code>）分隔，每段=一个场景；你只需对齐人名/背景。</div>
  <div class="g2"><div class="mfield" id="im_namefld"><label>新项目名（续传到当前项目则留空）</label><input id="im_name" placeholder="如：我的故事合集"></div>
   <div class="mfield"><label>书名(可空)</label><input id="im_title"></div></div>
  <div class="mfield"><label>上传 .txt / .md（或直接粘贴到下方）</label><input type="file" id="im_file" accept=".txt,.md,text/plain"></div>
  <div class="mfield"><label>剧本文本</label><textarea id="im_text" rows="10" placeholder="在此粘贴…（用 === 分隔不同场景/故事）"></textarea></div>
  <label style="display:block;margin:6px 0;font-size:13px"><input type="checkbox" id="im_conv" checked> AI 转换成对白格式（推荐；若你已用本工具方言写好，取消此项保留原样）</label>
  <label style="display:block;margin:6px 0;font-size:13px"><input type="checkbox" id="im_append" onchange="document.getElementById('im_namefld').style.opacity=this.checked?0.4:1"> 续传到<b>当前项目</b>正文（分批导长剧本：接着已有编号往后排，原结尾自动接上新首场）</label>
  <div class="mbtns"><span id="im_stat" class="muted" style="margin-right:auto"></span><button class="ghost" onclick="closeModal()">取消</button><button onclick="doImport()" id="bimp">导入并生成</button></div>`;
 document.getElementById('modal').style.display='flex';
 document.getElementById('im_file').addEventListener('change',e=>{const f=e.target.files[0];if(!f)return;const rd=new FileReader();rd.onload=()=>{document.getElementById('im_text').value=rd.result;};rd.readAsText(f,'utf-8');});}
async function doImport(){const name=document.getElementById('im_name').value.trim();
 const text=document.getElementById('im_text').value.trim();
 if(!text){uiAlert('请粘贴或上传剧本文本');return;}
 const append=document.getElementById('im_append').checked;
 const bb=document.getElementById('bimp');bb.disabled=true;const st=document.getElementById('im_stat');
 if(!append&&name){st.textContent='新建项目…';const rn=await j('/api/newproject',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});if(!rn.ok){bb.disabled=false;st.textContent='建项目失败:'+rn.err;return;}}
 st.textContent='AI 转换中…(按场景并发，长文本要等一会)';
 const r=await j('/api/import',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text,append,convert:document.getElementById('im_conv').checked,title:document.getElementById('im_title').value.trim()})});
 bb.disabled=false;
 if(!r.ok){st.textContent='导入失败:'+r.err;return;}
 closeModal();await reInit();tab='play';markTab();playStart2();
 await uiAlert(`已导入 ${r.scenes} 个场景${append?`（续在第 ${r.from} 场起）`:''}${r.truncated?'（超400场已截断，可分批续传）':''}。已切到「试玩」跑一遍；用「地图」连分支、「导出」出成品。`,'导入完成');}
async function openTrash(){const d=await j('/api/trash');const b=document.getElementById('modalbox');
 const prow=n=>`<div class="acard" style="display:flex;align-items:center;gap:8px"><span style="flex:1">📁 ${esc(n)}</span><button class="ghost" onclick='restoreProj("${esc(n)}")'>还原</button></div>`;
 const srow=s=>`<div class="acard" style="display:flex;align-items:center;gap:8px"><span style="flex:1">🎬 ${esc(s.orig)}</span><button class="ghost" onclick='restoreScene("${esc(s.bak)}","${esc(s.orig)}")'>还原</button></div>`;
 b.innerHTML=`<h3>♻ 回收站</h3>
  <div class="mfield"><label>删除的项目（${d.projects.length}）· 在 ${esc(d.trashRel)}/</label>${d.projects.map(prow).join('')||'<span class="muted">无</span>'}</div>
  <div class="mfield"><label>删除的场景（${d.scenes.length}）· 在 剧本/.backup/</label>${d.scenes.map(srow).join('')||'<span class="muted">无</span>'}</div>
  <div class="mmsg" style="font-size:12px;color:#888">还原项目=移回工作区；还原场景=写回原路线。最近一步删除也可用顶部「↶撤销」。</div>
  <div class="mbtns"><button id="_ok">关闭</button></div>`;
 document.getElementById('modal').style.display='flex';b.querySelector('#_ok').onclick=closeModal;}
async function restoreProj(name){const r=await j('/api/restore',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'project',name})});
 if(r.ok){await uiAlert('已还原项目：'+name+'（用「切换▾」打开）','还原');openTrash();}else uiAlert(r.err||'失败');}
async function restoreScene(bak,orig){const r=await j('/api/restore',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'scene',bak,orig})});
 if(r.ok){await loadFlow();if(tab=='map')renderMap();await uiAlert('已还原场景：'+orig,'还原');openTrash();}else uiAlert(r.err||'失败');}
async function delProject(path,title){document.getElementById('projlist').style.display='none';
 if(!(await uiConfirm(`删除剧本项目「${title}」？\n整个项目会移入工作区的 .trash（可手动找回），不是彻底删除。`,'删除项目',true)))return;
 const r=await j('/api/delproject',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path})});
 if(!r.ok){uiAlert(r.err||'删除失败');return;}
 if(r.switched){await reInit();await uiAlert('已删除并切换到：'+document.getElementById('projname').textContent);}
 else await uiAlert('已移入 .trash：'+r.trash);}
async function switchProj(path){document.getElementById('projlist').style.display='none';
 const r=await j('/api/switch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path})});
 if(r.ok){document.getElementById('projname').textContent=r.title;cur=null;document.getElementById('ed').value='';document.getElementById('curid').textContent='（选左侧场景）';await reInit();}}
async function reInit(){await loadFlow();const m=await j('/api/meta');document.getElementById('projname').textContent=m.title;
 if(!FLOW.order.length){openSetup(false);}else{tab='prev';markTab();renderPane();}}
async function loadFlow0(){await loadFlow();if(!FLOW.order.length){openSetup();}}
loadFlow0();
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser(prog="nv vn", description="galgame/视觉小说分支剧本子系统")
    sub = ap.add_subparsers(dest="cmd")
    pn = sub.add_parser("new", help="脚手架 galgame 剧本工程（无LLM）")
    pn.add_argument("--dir", default="")
    pn.add_argument("--heroines", default="莱,慧", help="逗号分隔女主名，每人一条线 + True End")
    pn.add_argument("--force", action="store_true")
    pg = sub.add_parser("gen", help="LLM 自动生成整本/单线/单场（planner 企划 + deepseek 对白）")
    pg.add_argument("--premise", default="", help="一句话设定（整本生成必填）")
    pg.add_argument("--gametype", default="galgame恋爱", choices=list(GAMETYPES.keys()),
                    help="游戏类型：galgame恋爱 / 侦探推理 / 恐怖生存（nv vn types 看全）")
    pg.add_argument("--title", default="", help="书名（写入设定，供导出/工作室显示）")
    pg.add_argument("--setting", default="", help="世界背景：日漫校园/现代都市/仙侠/古风/科幻/废土/西幻…（nv vn settings 看全）")
    pg.add_argument("--heroines", default="", help="女主名，逗号分隔（缺省让企划自拟）")
    pg.add_argument("--genre", default="galgame视觉小说")
    pg.add_argument("--tone", default="", help="基调，缺省 日系校园/纯爱/治愈")
    pg.add_argument("--innovate", default="medium", choices=["low", "medium", "high"])
    pg.add_argument("--length", dest="length_vn", default="中篇", choices=["短篇", "中篇", "长篇", "巨制"],
                    help="篇幅：决定场数规模(galgame 富节拍展开·其它类型按倍率放大)")
    pg.add_argument("--common", type=int, default=4, help="共通线场数(galgame 由 --length 自动定)")
    pg.add_argument("--per-route", dest="per_route", type=int, default=5, help="每条女主线场数(galgame 由 --length 自动定)")
    pg.add_argument("--endings", default="3", choices=["2", "3"], help="结局档：2=True/Bad，3=True/Good/Bad(默认，线≥4场)")
    pg.add_argument("--route", default="", help="只(重)生成某条线，如 莱 / 共通线 / 结局")
    pg.add_argument("--scene", default="", help="只(重)生成某一场，如 莱线/02")
    pg.add_argument("--planner", default="", choices=["", "openai", "deepseek"], help="企划/结构模型，缺省 reporter(openai)")
    pg.add_argument("--writer", default="", choices=["", "openai", "deepseek"], help="对白模型，缺省 writer(deepseek)")
    pg.add_argument("--plan-only", dest="plan_only", action="store_true", help="只出企划蓝图供审/改，不写正文")
    pg.add_argument("--from-bible", dest="from_bible", action="store_true", help="据已存蓝图写正文（跳过企划，复用 .nv/vn_bible.json）")
    pg.add_argument("--changed", action="store_true", help="配 --from-bible：只重生成『企划指纹』变了的场，保留未受影响(含手改)的场")
    pg.add_argument("--regen-plan", dest="regen_plan", action="store_true", help="重出企划蓝图（覆盖旧蓝图）")
    pg.add_argument("--no-finish", dest="no_finish", action="store_true", help="跳过 Stage4 收尾（去AI腔润色+全局复检）")
    pg.add_argument("--dial", default="", help="单场/整线重写的调档：更甜/更虐/更短/更长/换视角/更含蓄…")
    pg.add_argument("--variants", type=int, default=1, help="单场重写出几个候选(配 --scene)，挑一个")
    pg.add_argument("--dir", default="")
    pg.add_argument("--force", action="store_true", help="覆盖已存在场景（自动备份）")
    ps = sub.add_parser("serve", help="本地剧本工作室：浏览全流程 + 随时编辑保存 + 校验 + LLM 重写")
    ps.add_argument("--port", type=int, default=8771)
    ps.add_argument("--planner", default="", choices=["", "openai", "deepseek"])
    ps.add_argument("--writer", default="", choices=["", "openai", "deepseek"])
    pnx = sub.add_parser("next", help="写作驾驶舱：你在哪一步 + 下一步建议")
    pnx.add_argument("--dir", default="")
    pst = sub.add_parser("status", help="同 next（驾驶舱别名）")
    pst.add_argument("--dir", default="")
    pdoc = sub.add_parser("doctor", help="剧作顾问(LLM·只建议不改)：场景是否转/転冲击/声口/节奏选择")
    pdoc.add_argument("--route", default="")
    pdoc.add_argument("--scene", default="")
    pdoc.add_argument("--model", default="", choices=["", "openai", "deepseek"], help="缺省 auditor(deepseek)，openai 更锋利")
    pdoc.add_argument("--dir", default="")
    prc = sub.add_parser("repcheck", help="无LLM·全剧本重复/口头禅检测")
    prc.add_argument("--dir", default="")
    pds = sub.add_parser("deslop", help="LLM·润色去重(改重复最多的几场·防同质)")
    pds.add_argument("--max", type=int, default=8, help="最多润色几场")
    pds.add_argument("--writer", default="", choices=["", "openai", "deepseek"])
    pds.add_argument("--dir", default="")
    psy = sub.add_parser("synopsis", help="生成故事大纲(有戏剧张力·展现结构与各结局，LLM)")
    psy.add_argument("--planner", default="", choices=["", "openai", "deepseek"])
    psy.add_argument("--dir", default="")
    pdt = sub.add_parser("details", help="生成设定详情(扩写大纲里的关键事件/事物/角色/组织，LLM)")
    pdt.add_argument("--planner", default="", choices=["", "openai", "deepseek"])
    pdt.add_argument("--dir", default="")
    pp = sub.add_parser("polish", help="层4·全局复检：跨场矛盾+伏笔埋收核对+节奏点评(LLM·默认只报告)")
    pp.add_argument("--deslop", action="store_true", help="顺带润色去重(改写重复最多的几场)")
    pp.add_argument("--fix", action="store_true", help="同 --deslop")
    pp.add_argument("--max", type=int, default=8, help="润色场数上限")
    pp.add_argument("--planner", default="", choices=["", "openai", "deepseek"])
    pp.add_argument("--writer", default="", choices=["", "openai", "deepseek"])
    pp.add_argument("--dir", default="")
    pm = sub.add_parser("merge", help="把多个 VN 项目拼成一个大剧本（卷1→卷2→…连续可走）")
    pm.add_argument("projects", nargs="+", help="要拼接的项目目录（按卷序；可写工作区下的相对名）")
    pm.add_argument("--into", default="", help="输出项目目录（默认工作区下 <标题>）")
    pm.add_argument("--title", default="", help="拼接后剧本标题")
    sub.add_parser("settings", help="列出可用世界背景层（日漫校园/仙侠/科幻/废土…）")
    sub.add_parser("types", help="列出可用游戏类型（galgame恋爱/侦探推理/恐怖生存…）")
    sub.add_parser("graph", help="渲染并校验 DAG 路线图")
    pv = sub.add_parser("validate", help="VN 版确定性校验")
    pv.add_argument("--json", action="store_true")
    pv.add_argument("--at", type=int, default=None)
    pr = sub.add_parser("route", help="单路线工作台")
    pr.add_argument("route")
    pe = sub.add_parser("export", help="导出网页阅读器 + 可读txt + 所有故事线 + Unity(json/ink/yarn)")
    pe.add_argument("--format", default="both", choices=["web", "txt", "both", "storylines", "unity"])
    pe.add_argument("--dir", default="")
    pe.add_argument("--title", default="")
    a = ap.parse_args()
    if a.cmd == "new":
        cmd_new(a)
    elif a.cmd == "gen":
        cmd_gen(a)
    elif a.cmd == "serve":
        cmd_serve(a)
    elif a.cmd in ("next", "status"):
        cmd_status(a)
    elif a.cmd == "doctor":
        cmd_doctor(a)
    elif a.cmd == "repcheck":
        cmd_repcheck(a)
    elif a.cmd == "deslop":
        cmd_deslop(a)
    elif a.cmd == "merge":
        cmd_merge(a)
    elif a.cmd == "polish":
        cmd_polish(a)
    elif a.cmd == "synopsis":
        cmd_synopsis(a)
    elif a.cmd == "details":
        cmd_details(a)
    elif a.cmd == "settings":
        cmd_settings(a)
    elif a.cmd == "types":
        cmd_types(a)
    elif a.cmd == "graph":
        cmd_graph(a)
    elif a.cmd == "validate":
        cmd_validate(a)
    elif a.cmd == "route":
        cmd_route(a)
    elif a.cmd == "export":
        cmd_export(a)
    else:
        ap.print_help()
        print()
        try:
            cmd_status(argparse.Namespace(dir=""))   # 无子命令 → 顺带显示驾驶舱
        except Exception:
            pass


if __name__ == "__main__":
    main()

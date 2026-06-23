# -*- coding: utf-8 -*-
"""
审计引擎 (audit.py) —— 合并 review/refine + 连续性对账
=====================================================
把"语感审稿"(原 review/refine) 与"连续性对账"(制作管线 v2 的七维) 统一成一个引擎，
输出**结构化 issue**(severity/dimension/location/evidence/suggestion)，既出 JSON 也出
人读报告，便于看板统计。再加 sweep(段落巡检) 与 extract(写后状态变更 diff，待作者确认)。

子命令：
  continuity <章文件> [--at N]   连续性审计：对照账本切片+邻章，查七维硬伤
  style      <章文件>            文风审计：病句/语域/AI味/外貌/节奏
  all        <章文件> [--at N]   两者都跑
  sweep      <起> <止>           段落巡检：逐章连续性 + 聚合计数
  extract    <章文件>            写后状态变更提取 → 章节工作区/<NNN>/state_diff.md(待确认)

用法：
  uv run --with openai 工具/audit.py all 章节/第080章-取石.md --at 80
  uv run --with openai 工具/audit.py sweep 65 80
  uv run --with openai 工具/audit.py extract 章节/第080章-取石.md
"""
import argparse, glob, json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib, ledger  # noqa: E402

# 项目数据根/产物目录一律【按调用时】经 nvlib.ppath() 解析，
# 跟随 nv use 切换的活动项目（NV_PROJECT）；不在导入时快照，避免锁死到默认项目。
def out_dir():
    return nvlib.ppath("审稿记录")            # 产物随书：<project>/审稿记录

def workspace_dir():
    return nvlib.ppath("章节工作区")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


# ---------- 章节定位 ----------
def chap_num_of(path):
    m = re.search(r"第\s*0*(\d+)\s*章", os.path.basename(path))
    return int(m.group(1)) if m else None


def chapter_file(n):
    """按章次找正文文件。"""
    for pat in (f"章节/第{n:03d}章*.md", f"章节/第{n}章*.md"):
        hits = glob.glob(nvlib.ppath(pat))
        if hits:
            return hits[0]
    return None


def read_chapter(path):
    # 绝对路径直接用；相对路径经 nvlib.ppath() 解析到【当前活动项目】根。
    fp = nvlib.ppath(path)
    return open(fp, encoding="utf-8").read()


def chars_of(text):
    """从 frontmatter 抽 出场人物: [a, b]。"""
    m = re.search(r"出场人物\s*[:：]\s*\[([^\]]*)\]", text)
    if not m:
        return []
    return [x.strip() for x in re.split(r"[,，、]", m.group(1)) if x.strip()]


def neighbors(n, back=2):
    """前 back 章的正文（截断），给连续性审计当近景。"""
    out = []
    for k in range(max(1, n - back), n):
        fp = chapter_file(k)
        if fp:
            t = open(fp, encoding="utf-8").read()
            out.append(f"【前文·第{k}章（节选）】\n{t[-1800:]}")
    return "\n\n".join(out)


# ---------- 结构化报告 ----------
def render_issues(data, title):
    """JSON issues → 人读 markdown + 计数。"""
    issues = data.get("issues", []) if isinstance(data, dict) else []
    sm = data.get("summary", {}) if isinstance(data, dict) else {}
    cnt = {"critical": 0, "major": 0, "minor": 0}
    lines = [f"## {title}"]
    if not issues:
        lines.append("（未返回结构化 issue；见下方原始输出）")
    for it in issues:
        sev = it.get("severity", "minor"); cnt[sev] = cnt.get(sev, 0) + 1
        fix = "✅可自动改" if it.get("auto_fixable") else "✋需作者定"
        lines.append(
            f"\n- **[{sev}·{it.get('dimension','')}]** {it.get('location','')}　{fix}\n"
            f"  - 原文：{it.get('quote','')}\n"
            f"  - 问题：{it.get('problem','')}\n"
            + (f"  - 依据：{it.get('evidence','')}\n" if it.get('evidence') else "")
            + f"  - 改法：{it.get('suggestion','')}")
    verdict = sm.get("verdict", "")
    return "\n".join(lines), cnt, verdict


def run_audit(provider, sys_prompt, user, title):
    cfg = nvlib.load_keys()
    client, model = nvlib.client_for(cfg, provider)
    raw = nvlib.chat(client, model, sys_prompt, user, temperature=0.3)
    data = nvlib.extract_json(raw, kind="object")
    if data:
        md, cnt, verdict = render_issues(data, title)
        return md, cnt, verdict, data, raw
    return f"## {title}\n（未能解析为结构化 JSON，原始输出如下）\n\n{raw}", \
           {"critical": 0, "major": 0, "minor": 0}, "", None, raw


# ---------- 各审计维度 ----------
def audit_continuity(path, at=None):
    text = read_chapter(path)
    n = at or chap_num_of(path)
    names = chars_of(text) or [ledger.protagonist()]
    ctx = ledger.inject_text(names, n)
    near = neighbors(n) if n else ""
    depth = ""
    try:
        import interact
        depth = ("\n\n" + interact.core_text(names) + "\n\n" + interact.pairs_text(names, at=n)
                 + "\n\n" + interact.pairs_history_text(names, at=n))
    except Exception:
        pass
    sysp = nvlib.load_prompt("audit_continuity")
    user = (f"【故事状态账本切片（截至第{n}章）】\n{ctx}{depth}\n\n{near}\n\n"
            f"【待审本章正文（第{n}章）】\n{text}\n\n请按七维做连续性审计；额外查：角色是否按其"
            "**真实内核+自我逻辑**行动(没被压平成纯好/坏)、对白是否贴**关系等级×情况**(称呼/能说不能说/潜台词)、"
            "与**历史交互**有无前后走形。严格输出 JSON。")
    print(f"🔎 连续性审计（第{n}章，出场：{'/'.join(names)}）…")
    return run_audit(nvlib.conf("models", "auditor", "deepseek"), sysp, user, f"连续性审计·第{n}章")


def audit_style(path, at=None):
    text = read_chapter(path)
    style = ""
    sp = nvlib.ppath("设定/文风.md")
    if os.path.exists(sp):
        style = "\n【参考·书级文风（最优先）】\n" + open(sp, encoding="utf-8").read()
    # 叠加当前选定题材的文风预设：让文风审计按该题材的语域/禁词/爽点结构来查
    try:
        import genre
        gname, gtext = genre.load_preset()
        if gtext:
            style += f"\n\n【参考·题材文风预设：{gname}（语域禁词与本题材违和按此查）】\n{gtext}"
    except Exception:
        pass
    # 叠加本书设定创新点：守住"不落俗套"，查是否退回了被本书 twist 掉的常见套路
    ip = nvlib.ppath("设定/设定创新.md")
    if os.path.exists(ip):
        style += "\n\n【参考·本书设定创新点（不得退回这些被 twist 掉的俗套）】\n" + open(ip, encoding="utf-8").read()
    sysp = nvlib.load_prompt("audit_style")
    user = f"【待审正文】\n{text}\n{style}\n\n请按文风维度审稿，结合书级文风/题材语域/本书创新点(守住不落俗套)，严格输出 JSON。"
    print(f"✍️ 文风审计：{os.path.basename(path)} …")
    return run_audit(nvlib.conf("models", "reviewer", "deepseek"), sysp, user, "文风审计")


def save_report(path, sections, counts_list):
    out = out_dir()
    os.makedirs(out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = os.path.splitext(os.path.basename(path))[0]
    out_path = os.path.join(out, f"{stamp}-audit-{name}.md")
    total = {"critical": 0, "major": 0, "minor": 0}
    for c in counts_list:
        for k in total:
            total[k] += c.get(k, 0)
    head = (f"# 审计报告：{name}\n\n> {stamp}\n\n"
            f"**计数**：critical {total['critical']} ｜ major {total['major']} ｜ minor {total['minor']}\n\n---\n\n")
    open(out_path, "w", encoding="utf-8").write(head + "\n\n---\n\n".join(sections))
    return out_path, total


def cmd_audit(path, typ, at):
    sections, counts = [], []
    if typ in ("continuity", "all"):
        md, cnt, _, _, _ = audit_continuity(path, at); sections.append(md); counts.append(cnt)
    if typ in ("style", "all"):
        md, cnt, _, _, _ = audit_style(path, at); sections.append(md); counts.append(cnt)
    out_path, total = save_report(path, sections, counts)
    print("\n".join(sections))
    print(f"\n📊 计数：critical {total['critical']} ｜ major {total['major']} ｜ minor {total['minor']}")
    print(f"📄 报告：{out_path}")


# ---------- sweep 段落巡检 ----------
def cmd_sweep(start, end):
    rows, grand = [], {"critical": 0, "major": 0, "minor": 0}
    for n in range(start, end + 1):
        fp = chapter_file(n)
        if not fp:
            continue
        _, cnt, verdict, _, _ = audit_continuity(fp, n)
        for k in grand:
            grand[k] += cnt.get(k, 0)
        rows.append((n, cnt, verdict))
        print(f"  第{n}章：critical {cnt['critical']} major {cnt['major']} minor {cnt['minor']}  {verdict}")
    out = out_dir()
    os.makedirs(out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(out, f"{stamp}-sweep-{start}-{end}.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(f"# 段落巡检 第{start}-{end}章\n\n> {stamp}\n\n")
        f.write(f"**合计**：critical {grand['critical']} ｜ major {grand['major']} ｜ minor {grand['minor']}\n\n")
        f.write("| 章 | critical | major | minor | 总判 |\n|----|----|----|----|----|\n")
        for n, c, v in rows:
            f.write(f"| {n} | {c['critical']} | {c['major']} | {c['minor']} | {v} |\n")
    print(f"\n📊 合计：critical {grand['critical']} ｜ major {grand['major']} ｜ minor {grand['minor']}")
    print(f"📄 巡检报告：{out_path}")


# ---------- extract 写后状态变更（Derived 层，待确认） ----------
def cmd_extract(path):
    text = read_chapter(path)
    n = chap_num_of(path) or 0
    sysp = nvlib.load_prompt("extract_state")
    user = f"【第{n}章正文】\n{text}\n\n请抽取本章状态变化，严格输出 JSON。"
    cfg = nvlib.load_keys()
    client, model = nvlib.client_for(cfg, nvlib.conf("models", "auditor", "deepseek"))
    print(f"📦 抽取第{n}章状态变更…")
    raw = nvlib.chat(client, model, sysp, user, temperature=0.2)
    data = nvlib.extract_json(raw, kind="object") or {}
    wdir = os.path.join(workspace_dir(), f"{n:03d}")
    os.makedirs(wdir, exist_ok=True)
    json.dump(data, open(os.path.join(wdir, "extracted_state.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    md = [f"# 第{n}章·状态变更提案（Derived·待作者确认）\n",
          "> AI 从正文抽取，**确认无误后再回写 追踪/ 账本**；不自动入库。\n"]
    ec = data.get("entity_changes", [])
    if ec:
        md.append("## 实体状态变化")
        for c in ec:
            md.append(f"- **{c.get('entity','')}**（第{c.get('chapter',n)}章）：{c.get('change','')}")
    tl = data.get("timeline", {})
    if tl:
        md.append("\n## 时间线\n- " + " ｜ ".join(f"{k}:{v}" for k, v in tl.items() if v))
    ev = data.get("event_effects", [])
    if ev:
        md.append("\n## 事件影响")
        for e in ev:
            md.append(f"- {e.get('event','')}：{e.get('scope','')}；后果 {e.get('ongoing','')}；收束 {e.get('closed')}")
    fs = data.get("foreshadowing", [])
    if fs:
        md.append("\n## 伏笔")
        for f in fs:
            md.append(f"- [{f.get('id','')}] {f.get('action','')}：{f.get('detail','')}")
    rc = data.get("relationship_changes", [])
    if rc:
        md.append("\n## 关系变化（人物/势力，apply 后按时间态写入 kg）")
        for r in rc:
            md.append(f"- {r.get('src','')} ↔ {r.get('dst','')} → [{r.get('new_type','')}, "
                      f"{r.get('new_strength',0):+d}] 自第{r.get('from_chapter',n)}章：{r.get('note','')}")
    ia = data.get("interactions", [])
    if ia:
        md.append("\n## 角色交互简记（apply 后入 追踪/交互记录.md，供重逢回顾）")
        for it in ia:
            lo = it.get("leftover", "")
            md.append(f"- {it.get('a','')} ↔ {it.get('b','')}：{it.get('summary','')}"
                      + (f"（遗留：{lo}）" if lo and lo not in ("无", "-", "—") else ""))
    mc = data.get("memory_cost", {})
    if mc and any(mc.values()):
        md.append("\n## 忘却代价")
        md.append(f"- 动力：{mc.get('force_used','')}｜裂痕：{mc.get('crack','')}｜"
                  f"首失：{mc.get('lost_memory','')}｜等级：{mc.get('level','')}")
        if mc.get("note"):
            md.append(f"- ⚠ {mc['note']}")
    notes = data.get("notes", [])
    if notes:
        md.append("\n## ⚠ 需作者注意\n" + "\n".join(f"- {x}" for x in notes))
    diff_path = os.path.join(wdir, "state_diff.md")
    open(diff_path, "w", encoding="utf-8").write("\n".join(md) + "\n")
    print("\n".join(md))
    print(f"\n📄 状态变更提案：{diff_path}")
    print("→ 核对无误后，手动/让我把这些变化回写进 追踪/实体/<名>.md 等账本。")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("continuity", "style", "all"):
        p = sub.add_parser(c); p.add_argument("file"); p.add_argument("--at", type=int, default=None)
    # 裸 `audit <file>` 默认 all：用 --type 选择
    pa = sub.add_parser("run"); pa.add_argument("file")
    pa.add_argument("--type", default="all", choices=["all", "continuity", "style"])
    pa.add_argument("--at", type=int, default=None)
    sw = sub.add_parser("sweep"); sw.add_argument("start", type=int); sw.add_argument("end", type=int)
    ex = sub.add_parser("extract"); ex.add_argument("file")
    args = ap.parse_args()

    if args.cmd in ("continuity", "style", "all"):
        cmd_audit(args.file, args.cmd, args.at)
    elif args.cmd == "run":
        cmd_audit(args.file, args.type, args.at)
    elif args.cmd == "sweep":
        cmd_sweep(args.start, args.end)
    elif args.cmd == "extract":
        cmd_extract(args.file)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""
确定性校验器 (validate.py) —— 不调模型的"账本法官"
====================================================
LLM 适合判断动机/人设/语感；硬规则账本不该交给模型。本模块把 追踪/*.md 与
章节/ frontmatter 里【已经用文字写死的铁律】变成代码，零模型成本、可重复、稳定。

与 audit.py 同构的结构化 issue：{severity, dimension, location, problem, evidence,
suggestion, auto_fixable}。severity ∈ critical/major/minor。既出人读报告，也出 JSON
（喂给 indexdb.py 的 audit_issues，让看板追踪质量债务）。

校验维度（dimension）：
  chapter    章号连续 / frontmatter 齐全 / 文件名↔标题一致 / 出场人物在库
  memory     忘却铁律：裂痕单向累加 / 首次失真唯一 / 失真分级 / 作者自标⚠待修
  foreshadow 伏笔逾期 / ID 唯一 / 格式
  event      已收束却仍有后果 / 未来事件泄漏
  timeline   章次覆盖 / 季节倒退
  pace       小钩子每章 / 大钩子每 10-20 章（节拍参数见 config.toml [pace]）
  alias      实体别名未归并

子命令：
  run  [--at N] [--json] [章文件]   全量校验（或单章 frontmatter）
用法：
  uv run 工具/validate.py run --at 82
  uv run 工具/validate.py run 章节/第080章-一线.md
  uv run 工具/validate.py run --json        # 输出 JSON（入库用）
"""
import argparse, glob, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import ledger  # noqa: E402  复用 read_table/chap_num/load_entities/kg_resolve/foreshadow_rows
import nvlib    # noqa: E402

ROOT = nvlib.project()
TRACK = os.path.join(ROOT, "追踪")
CH_DIR = os.path.join(ROOT, "章节")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


# ---------- issue 构造 ----------
def issue(sev, dim, loc, problem, suggestion, evidence="", auto=False):
    return {"severity": sev, "dimension": dim, "location": loc, "problem": problem,
            "evidence": evidence, "suggestion": suggestion, "auto_fixable": auto}


REQUIRED_FRONTMATTER = ["章节", "标题", "卷", "出场人物", "场景", "字数", "状态"]


# ---------- frontmatter ----------
def parse_frontmatter(text):
    """读 --- ... --- 之间的 key: value，返回 dict（缺失则空）。"""
    m = re.match(r"\s*---\s*\n(.*?)\n---", text, re.S)
    fm = {}
    if not m:
        return fm
    for line in m.group(1).splitlines():
        if ":" in line or "：" in line:
            k, v = re.split(r"[:：]", line, 1)
            fm[k.strip()] = v.strip()
    return fm


def chapter_files():
    """返回 [(num, path, basename)]，按章次升序。"""
    out = []
    for p in glob.glob(os.path.join(CH_DIR, "第*.md")):
        n = ledger.chap_num(os.path.basename(p))
        if n:
            out.append((n, p, os.path.basename(p)))
    out.sort(key=lambda x: x[0])
    return out


def now_chapter():
    files = chapter_files()
    return files[-1][0] if files else 0


# ---------- chapter 维度 ----------
def check_chapters(at=None):
    out = []
    files = chapter_files()
    if not files:
        return out
    nums = [n for n, _, _ in files if (at is None or n <= at)]
    # 1) 章号连续
    full = set(range(1, max(nums) + 1))
    missing = sorted(full - set(nums))
    if missing:
        out.append(issue("major", "chapter", "章节/",
                         f"章号不连续，缺失 {len(missing)} 章：{missing[:20]}{'…' if len(missing) > 20 else ''}",
                         "补齐缺失章次或确认是否有意跳号"))
    seen = {}
    ent_secs = ledger.load_entities()
    for n, path, base in files:
        if at is not None and n > at:
            continue
        # 重复章号
        seen.setdefault(n, []).append(base)
        text = open(path, encoding="utf-8").read()
        fm = parse_frontmatter(text)
        # 2) frontmatter 齐全
        miss = [k for k in REQUIRED_FRONTMATTER if not fm.get(k)]
        if miss:
            out.append(issue("minor", "chapter", base,
                             f"frontmatter 缺字段：{'/'.join(miss)}",
                             f"补全 {'/'.join(miss)}"))
        # 3) 文件名↔标题一致
        mfn = re.search(r"第\d+章-(.+)\.md$", base)
        ft = (fm.get("标题") or "").strip()
        if mfn and ft and mfn.group(1).strip() != ft:
            out.append(issue("minor", "chapter", base,
                             f"文件名标题「{mfn.group(1)}」≠ frontmatter 标题「{ft}」",
                             "统一两处标题", auto=True))
        # 4) 出场人物在库
        chars = _parse_chars(fm.get("出场人物", ""))
        for nm in chars:
            if not _known_entity(nm, ent_secs):
                out.append(issue("minor", "chapter", base,
                                 f"出场人物「{nm}」未在 kg.db / 实体账本中登记",
                                 f"若是新角色，建档 追踪/实体/{nm}.md 并 nv kg build；若是别名，归并"))
    for n, bases in seen.items():
        if len(bases) > 1:
            out.append(issue("critical", "chapter", "章节/",
                             f"第{n}章有多个文件：{bases}", "删除重复，保留一个权威稿"))
    return out


def _parse_chars(s):
    s = s.strip().strip("[]")
    return [x.strip() for x in re.split(r"[,，、]", s) if x.strip()]


def _known_entity(name, ent_secs):
    if ledger.kg_known(name):               # 容错：精确名/别名/去注释基名(陆沉≈陆沉（主角）)
        return True
    canon = ledger.kg_resolve(name)
    if canon != name:                       # kg 能解析（含别名）即视为已登记
        return True
    for s in ent_secs:
        if s["short"] == name or name in s["heading"]:
            return True
    return False


# ---------- memory 维度（忘却铁律） ----------
LEVEL_RANK = [("一整桩", 5), ("一段", 5), ("一桩", 5), ("一张脸", 4), ("脸", 4),
              ("一个清晨", 3), ("清晨", 3), ("一句话", 2), ("一句", 2),
              ("气味", 1), ("味道", 1), ("味", 1)]


def _level_rank(s):
    for kw, r in LEVEL_RANK:
        if kw in (s or ""):
            return r
    return 0


def check_memory(at=None):
    out = []
    rows = ledger.read_table(os.path.join(TRACK, "忘却清单.md"))
    crack_seq = []          # (章, 裂痕原文) 用于查"减少/愈合"违规
    first_losses = {}       # 记忆关键词 -> 首次引爆章
    for r in rows:
        if len(r) < 6:
            continue
        ch = ledger.chap_num(r[0])
        if ch is None or (at is not None and ch > at):
            continue
        crack, lost, level, status = r[2], r[3], r[4], r[5]
        # a) 裂痕单向累加：出现"减/愈合/修复/复原/淡了"视为违反单向累加
        if re.search(r"(减|愈合|修复|复原|淡了|消退|回填)", crack):
            out.append(issue("critical", "memory", f"忘却清单·第{ch}章",
                             f"吊坠裂痕疑似回退（违反『单向累加』）：{crack}",
                             "裂痕只增不减；改为『再深一分/无新增』", evidence="铁律②裂痕单向累加"))
        crack_seq.append((ch, crack))
        # b) 首次失真唯一：抽取被书名号/引号标注的核心记忆词，看是否被当作"首次"重复引爆
        is_first = any(k in (status + lost) for k in ("首次引爆", "首个", "全书首"))
        cores = re.findall(r"\*\*(.+?)\*\*", lost) or re.findall(r"[「『](.+?)[」』]", lost)
        for core in cores:
            key = re.sub(r"[的之]", "", core)[:8]
            if not key:
                continue
            if is_first:
                if key in first_losses:
                    out.append(issue("critical", "memory", f"忘却清单·第{ch}章",
                                     f"「{core}」被标为首次丢失，但第{first_losses[key]}章已首次引爆过",
                                     "同一记忆只能首次引爆一次；本章改为『早空/再深一层』",
                                     evidence="铁律①首次引爆唯一"))
                else:
                    first_losses[key] = ch
        # c) 作者自标 ⚠待修：把人工 backlog 显式登记为可追踪 issue
        if "⚠" in status or "待修" in status:
            out.append(issue("major", "memory", f"忘却清单·第{ch}章",
                             f"作者标注待修：{status.strip()}",
                             "按标注修订忘却口径后清除标记", evidence="作者自标 backlog"))
    return out


# ---------- foreshadow 维度 ----------
def check_foreshadow(at=None):
    out = []
    rows = ledger.read_table(os.path.join(TRACK, "伏笔与回收.md"))
    now = at if at is not None else now_chapter()
    ids = {}
    for r in rows:
        if len(r) < 6:
            continue
        rid, content, plant, expect, status, note = r[:6]
        ids.setdefault(rid, 0)
        ids[rid] += 1
        if "已收" in status:
            continue
        ec = ledger.chap_num(expect)
        if ec is not None and ec < now:
            out.append(issue("major", "foreshadow", rid,
                             f"伏笔逾期未收（预计第{ec}章，今已第{now}章）：{content[:50]}",
                             "本章前后安排回收或显式改期", evidence=f"预计回收 {expect}｜状态 {status}"))
    for rid, c in ids.items():
        if c > 1 and rid.strip():
            out.append(issue("major", "foreshadow", rid,
                             f"伏笔 ID 重复 {c} 次", "合并或重新编号", auto=False))
        if rid.strip() and not re.match(r"^F\d{2,}$", rid.strip()):
            out.append(issue("minor", "foreshadow", rid,
                             f"伏笔 ID 格式异常「{rid}」", "统一为 Fxxx 格式"))
    return out


# ---------- event 维度 ----------
def check_events(at=None):
    out = []
    rows = ledger.read_table(os.path.join(TRACK, "事件影响.md"))
    now = at if at is not None else now_chapter()
    for r in rows:
        if len(r) < 6:
            continue
        event, occ, dur, scope, ongoing, closed = r[:6]
        ec = ledger.chap_num(occ)
        # a) 已收束却仍有后果：表内矛盾
        if "是" in closed and ongoing.strip() and ongoing.strip() not in ("—", "-", "无"):
            out.append(issue("major", "event", event[:24],
                             f"标记『已收束』却仍登记在生效后果：{ongoing[:50]}",
                             "要么改『否』，要么把残留后果移交新事件/伏笔",
                             evidence="事件影响表内自相矛盾"))
        # b) 未来事件泄漏
        if ec is not None and ec > now:
            out.append(issue("minor", "event", event[:24],
                             f"事件发生章次第{ec}章在当前进度（第{now}章）之后",
                             "确认是否提前登记了未来事件"))
    return out


# ---------- timeline 维度 ----------
SEASONS = [("冬", 0), ("春", 1), ("夏", 2), ("秋", 3)]


def _season(s):
    for kw, idx in SEASONS:
        if kw in (s or ""):
            return kw, idx
    return None, None


def check_timeline(at=None):
    out = []
    rows = ledger.read_table(os.path.join(TRACK, "时间线与季节.md"))
    prev = None  # (章, 季节名, idx)
    chs = set()
    for r in rows:
        if len(r) < 2:
            continue
        ch = ledger.chap_num(r[0])
        if ch is None or (at is not None and ch > at):
            continue
        chs.add(ch)
        name, idx = _season(r[1])
        if prev and name and prev[1]:
            pidx = prev[2]
            # 季节倒退：序号回退且非跨年（春1→冬0 视为倒退；冬0→秋3 也是倒退）。允许 +1 循环推进与同季。
            step = (idx - pidx) % 4
            if name != prev[1] and step == 3:  # 回退一个季节
                out.append(issue("minor", "timeline", f"第{prev[0]}→{ch}章",
                                 f"季节疑似倒退：{prev[1]}→{name}",
                                 "确认是否跨年或回忆插叙；否则修正季节"))
        if name:
            prev = (ch, name, idx)
    # 章次覆盖：当前进度的章在时间线里缺登记
    now = at if at is not None else now_chapter()
    if chs:
        miss = [n for n in range(min(chs), now + 1) if n not in chs]
        if miss:
            out.append(issue("minor", "timeline", "时间线与季节.md",
                             f"时间线缺 {len(miss)} 章登记：{miss[:15]}{'…' if len(miss) > 15 else ''}",
                             "补登缺失章的故事内时间/季节"))
    return out


# ---------- pace 维度（节奏与钩子） ----------
def big_hook_history(at=None):
    """已在 frontmatter 标注『大钩子』(非空)的章次列表，升序。供 pace 节拍器与本维度共用。"""
    out = []
    for n, p, _ in chapter_files():
        if at is not None and n > at:
            continue
        bh = (parse_frontmatter(open(p, encoding="utf-8").read()).get("大钩子") or "").strip()
        if bh and bh not in ("无", "—", "-", "/", "空"):
            out.append(n)
    return sorted(out)


def check_pace(at=None):
    """节奏与钩子的硬节拍（无 LLM）：
      · 小钩子：每章 frontmatter 应有『章尾钩子』(聚合未标注，提醒每章衔接下一章)。
      · 大钩子：每 big_hook_min~max 章应有一个推动主线的大转折(frontmatter『大钩子』)；间隔超上限报警。
    存量章多半还没标这些字段——本维度只发**聚合**提醒，不逐章刷屏。"""
    out = []
    files = [(n, p, b) for n, p, b in chapter_files() if at is None or n <= at]
    if not files:
        return out
    now = at if at is not None else now_chapter()
    try:
        hmin = int(nvlib.pconf("pace", "big_hook_min", 10) or 10)
        hmax = int(nvlib.pconf("pace", "big_hook_max", 20) or 20)
    except Exception:
        hmin, hmax = 10, 20

    # 小钩子：聚合未标注 章尾钩子 的章
    no_hook = []
    for n, p, _ in files:
        hook = (parse_frontmatter(open(p, encoding="utf-8").read()).get("章尾钩子") or "").strip()
        if not hook or hook in ("无", "—", "-"):
            no_hook.append(n)
    if no_hook:
        out.append(issue("minor", "pace", "章节/",
                         f"{len(no_hook)} 章未标注『章尾钩子』：{no_hook[:20]}{'…' if len(no_hook) > 20 else ''}",
                         "每章结尾都应留一个小钩子衔接下一章；写后在 frontmatter 补 `章尾钩子: <一句>`",
                         evidence="节拍：小钩子每章"))

    # 大钩子节拍：相邻大钩子 + 末个到 now 的间隔不得超 hmax
    bigs = big_hook_history(at)
    if not bigs:
        if now >= hmax:
            out.append(issue("major", "pace", "章节/",
                             f"全书 {now} 章未标注任何『大钩子』，无法保证每 {hmin}-{hmax} 章一个推动主线的大转折，剧情易趋平",
                             f"在推动主线的章 frontmatter 标 `大钩子: <一句>`；用 nv pace map 看节拍",
                             evidence=f"节拍：大钩子每 {hmin}-{hmax} 章"))
    else:
        spans, last = [], 0
        for m in bigs:
            spans.append((last, m)); last = m
        spans.append((last, now))
        for a_, b_ in spans:
            gap = b_ - a_
            if gap > hmax and b_ > a_:
                sev = "minor" if a_ == 0 else "major"   # 开篇爬坡可宽容，行进中从严
                out.append(issue(sev, "pace", f"第{(a_ + 1) if a_ else 1}-{b_}章",
                                 f"连续 {gap} 章无大钩子推动（上限 {hmax}），剧情可能趋平",
                                 f"在此区间安排一个推动主线的大转折并标 `大钩子:`（nv pace card 看节拍）",
                                 evidence=f"节拍：大钩子每 {hmin}-{hmax} 章"))
    return out


# ---------- alias 维度 ----------
def check_alias():
    out = []
    ent_secs = ledger.load_entities()
    canon_files = {}
    for s in ent_secs:
        short = s["short"]
        canon = ledger.kg_resolve(short)
        # 实体档名是另一个权威实体的别名 → 未归并
        if canon != short:
            out.append(issue("minor", "alias", f"实体/{short}",
                             f"实体档「{short}」其实是「{canon}」的别名，未归并",
                             f"并档进 {canon}，或在 kg 中确认两者不同"))
        canon_files.setdefault(canon, []).append(short)
    for canon, shorts in canon_files.items():
        if len(set(shorts)) > 1:
            out.append(issue("minor", "alias", canon,
                             f"同一实体存在多份档案：{sorted(set(shorts))}",
                             "合并为一档，别名写进 kg aliases"))
    return out


# ---------- 单章 frontmatter 校验 ----------
def check_single(path):
    fp = path if os.path.isabs(path) else os.path.join(ROOT, path)
    text = open(fp, encoding="utf-8").read()
    base = os.path.basename(fp)
    out = []
    fm = parse_frontmatter(text)
    miss = [k for k in REQUIRED_FRONTMATTER if not fm.get(k)]
    if miss:
        out.append(issue("minor", "chapter", base, f"frontmatter 缺字段：{'/'.join(miss)}",
                         f"补全 {'/'.join(miss)}"))
    mfn = re.search(r"第\d+章-(.+)\.md$", base)
    ft = (fm.get("标题") or "").strip()
    if mfn and ft and mfn.group(1).strip() != ft:
        out.append(issue("minor", "chapter", base,
                         f"文件名标题「{mfn.group(1)}」≠ frontmatter「{ft}」", "统一标题", auto=True))
    ent_secs = ledger.load_entities()
    for nm in _parse_chars(fm.get("出场人物", "")):
        if not _known_entity(nm, ent_secs):
            out.append(issue("minor", "chapter", base, f"出场人物「{nm}」未登记",
                             "建档或归并别名"))
    return out


# ---------- 汇总 ----------
def run(at=None, single=None, as_json=False):
    if single:
        issues = check_single(single)
        scope = os.path.basename(single)
    else:
        issues = []
        issues += check_chapters(at)
        issues += check_memory(at)
        issues += check_foreshadow(at)
        issues += check_events(at)
        issues += check_timeline(at)
        issues += check_pace(at)
        issues += check_alias()
        scope = f"全量（截至第{at}章）" if at else "全量"

    order = {"critical": 0, "major": 1, "minor": 2}
    issues.sort(key=lambda x: order.get(x["severity"], 3))
    cnt = {"critical": 0, "major": 0, "minor": 0}
    for it in issues:
        cnt[it["severity"]] = cnt.get(it["severity"], 0) + 1

    if as_json:
        print(json.dumps({"scope": scope, "summary": cnt, "issues": issues},
                         ensure_ascii=False, indent=2))
        return issues, cnt

    icon = {"critical": "🔴", "major": "🟠", "minor": "🟡"}
    print(f"# 确定性校验 · {scope}\n")
    print(f"**计数**：🔴 critical {cnt['critical']} ｜ 🟠 major {cnt['major']} ｜ 🟡 minor {cnt['minor']}\n")
    if not issues:
        print("✅ 未发现硬规则违规。")
        return issues, cnt
    cur = None
    for it in issues:
        if it["dimension"] != cur:
            cur = it["dimension"]; print(f"\n## {cur}")
        fix = "✅可自动改" if it["auto_fixable"] else ""
        print(f"\n- {icon.get(it['severity'],'·')} **[{it['severity']}]** {it['location']}　{fix}")
        print(f"  - 问题：{it['problem']}")
        if it["evidence"]:
            print(f"  - 依据：{it['evidence']}")
        print(f"  - 改法：{it['suggestion']}")
    return issues, cnt


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("file", nargs="?", default=None, help="可选：只校验单章 frontmatter")
    r.add_argument("--at", type=int, default=None)
    r.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd == "run":
        run(at=a.at, single=a.file, as_json=a.json)


if __name__ == "__main__":
    main()

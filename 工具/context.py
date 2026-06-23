# -*- coding: utf-8 -*-
"""
分层上下文包 (context.py) —— 写作/审计/修订拿到的上下文不该一样
================================================================
后期 nv start 注入会越来越肥。按用途分层组装，只给该给的：

  --mode write   写作包：出场人物【当下状态切片】+【防剧透关系】(--between/--at) +
                 忘却/时间线/在效事件/相关伏笔 + 当前题材【文风预设】。不带未来信息。
  --mode audit   审计包：全量真相——动态状态 + 完整关系(不防剧透) + 文风预设，给审计官对账。
  --mode revise  修订包：本章未关闭的质量债务(来自 novel_index.db) + 正文 + 文风预设。

出场角色：显式 --characters；缺省则从 章节/第NNN章 frontmatter 的"出场人物"读。

用法：
  uv run 工具/context.py 83 --mode write --characters 莱 艾德
  uv run 工具/context.py 82 --mode audit
  uv run 工具/context.py 82 --mode revise
"""
import argparse, os, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ledger, kg, validate, genre, pace, interact  # noqa: E402
import nvlib  # noqa: E402
try:
    import repcheck  # 预防式去重：把"本卷已超用体征/收法"注进写作包
except Exception:
    repcheck = None

ROOT = nvlib.project()
INDEX_DB = nvlib.state("novel_index.db")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def chars_for(n, explicit):
    if explicit:
        return explicit
    for nn, p, _ in validate.chapter_files():
        if nn == n:
            fm = validate.parse_frontmatter(open(p, encoding="utf-8").read())
            return validate._parse_chars(fm.get("出场人物", "")) or [ledger.protagonist()]
    return [ledger.protagonist()]


def style_pack():
    out = []
    gname, gtext = genre.load_preset()
    if gtext:
        out.append(f"## 风格包 · 题材【{gname}】\n{gtext}")
    sp = os.path.join(ROOT, "设定", "文风.md")
    if os.path.exists(sp):
        out.append(f"## 风格包 · 书级文风（最优先）\n{open(sp, encoding='utf-8').read()}")
    return "\n\n".join(out)


def chapter_text(n):
    for nn, p, _ in validate.chapter_files():
        if nn == n:
            return open(p, encoding="utf-8").read(), os.path.relpath(p, ROOT)
    return "", ""


def revise_issues(n):
    if not os.path.exists(INDEX_DB):
        return "（索引库未建：nv index && nv issues ingest）"
    c = sqlite3.connect(INDEX_DB)
    rows = list(c.execute(
        "SELECT id,severity,dimension,location,problem,suggestion FROM audit_issues "
        "WHERE chapter=? AND status IN('open','accepted') "
        "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END", (n,)))
    c.close()
    if not rows:
        return f"（第{n}章无未关闭质量债务）"
    out = []
    for i, sev, dim, loc, prob, sug in rows:
        out.append(f"- #{i} [{sev}·{dim}] {loc}：{prob}\n    改法：{sug}")
    return "\n".join(out)


def build(n, mode, chars):
    names = chars_for(n, chars)
    parts = [f"# 上下文包 · 第{n}章 · mode={mode} · 出场：{'/'.join(names)}\n"]

    if mode == "write":
        parts.append("> 写作包：只含当下与防剧透关系，不带未来信息。\n")
        parts.append("## 节奏与钩子（详略有度·先定本章戏份）\n" + pace.card_text(n))
        if repcheck is not None:
            try:
                budget = repcheck.budget_text(n)
                if budget:
                    parts.append("\n" + budget)
            except Exception:
                pass
        parts.append("\n" + ledger.inject_text(names, at=n))
        parts.append("\n" + kg.inject_text(names, between=True, at=n))   # 防剧透：只在场关系
        parts.append("\n" + interact.core_text(names))                  # 人物内核(作者层·表里层次)
        parts.append("\n" + interact.pairs_text(names, at=n))            # 两两互动指引(等级×情况)
        parts.append("\n" + interact.pairs_history_text(names, at=n))   # 历史交互(重逢回顾·防走形)
        parts.append("\n" + style_pack())
    elif mode == "audit":
        parts.append("> 审计包：全量真相，供对账（不防剧透）。\n")
        parts.append(ledger.inject_text(names, at=n))
        parts.append("\n" + kg.inject_text(names, between=False, at=n))  # 完整关系
        parts.append("\n" + interact.core_text(names))                  # 人物内核(查是否按真实内核行动·没被压平)
        parts.append("\n" + interact.pairs_text(names, at=n))            # 互动指引(查对话是否贴等级)
        parts.append("\n" + interact.pairs_history_text(names, at=n))   # 历史交互(查前后是否走形)
        parts.append("\n" + style_pack())
    elif mode == "revise":
        parts.append("> 修订包：本章质量债务 + 正文 + 文风。\n")
        parts.append("## 本章未关闭质量债务\n" + revise_issues(n))
        txt, rel = chapter_text(n)
        if txt:
            parts.append(f"\n## 本章正文（{rel}）\n{txt}")
        parts.append("\n" + style_pack())
    else:
        sys.exit("mode 须为 write|audit|revise")
    print("\n".join(parts))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chapter", type=int)
    ap.add_argument("--mode", default="write", choices=["write", "audit", "revise"])
    ap.add_argument("--characters", nargs="*", default=None)
    a = ap.parse_args()
    build(a.chapter, a.mode, a.characters)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""
进展推断 (nextstep.py) —— `nv next`，从文件产物推断"现在该干嘛"
==============================================================
不做强制状态机（对单人作者是负担），而是【从文件系统/产物推断当前章进展】，给一条
advisory 建议。链路对齐 SOP：草拟→审计→校验→抽取→回写→更进度。

每章可观测的产物：
  drafted    章节/第NNN章-*.md 存在
  audited    工具/审稿记录/*第NNN章*.md 存在
  extracted  章节工作区/NNN/extracted_state.json 存在
  applied    章节工作区/NNN/decisions.json 有 applied 类别

顺带提醒：未关闭质量债务数、逾期伏笔数、当前题材。

用法： uv run 工具/nextstep.py [--chapter N]
"""
import argparse, glob, json, os, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import validate, ledger, pace  # noqa: E402
import nvlib  # noqa: E402

ROOT = nvlib.project()
AUDIT_DIR = nvlib.ppath("审稿记录")
WORKSPACE = nvlib.ppath("章节工作区")
INDEX_DB = nvlib.state("novel_index.db")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def chapter_state(n):
    st = {"drafted": False, "audited": False, "extracted": False, "applied": False, "title": ""}
    files = [p for nn, p, _ in validate.chapter_files() if nn == n]
    if files:
        st["drafted"] = True
        fm = validate.parse_frontmatter(open(files[0], encoding="utf-8").read())
        st["title"] = fm.get("标题", "")
        st["path"] = os.path.relpath(files[0], ROOT)
    if glob.glob(os.path.join(AUDIT_DIR, f"*第{n:03d}章*.md")) or \
       glob.glob(os.path.join(AUDIT_DIR, f"*第{n}章*.md")):
        st["audited"] = True
    wdir = os.path.join(WORKSPACE, f"{n:03d}")
    if os.path.exists(os.path.join(wdir, "extracted_state.json")):
        st["extracted"] = True
    dp = os.path.join(wdir, "decisions.json")
    if os.path.exists(dp):
        try:
            if json.load(open(dp, encoding="utf-8")).get("applied"):
                st["applied"] = True
        except Exception:
            pass
    return st


def open_debt():
    if not os.path.exists(INDEX_DB):
        return None
    try:
        c = sqlite3.connect(INDEX_DB)
        n = c.execute("SELECT COUNT(*) FROM audit_issues WHERE status IN('open','accepted')").fetchone()[0]
        c.close(); return n
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chapter", type=int, default=None)
    a = ap.parse_args()

    now = a.chapter or validate.now_chapter()
    if not now:
        print("章节/ 下还没有章节。建议：先 nv start <出场角色> --at 1，写第001章。"); return
    st = chapter_state(now)
    title = f"《{st['title']}》" if st["title"] else ""

    print(f"# 写作驾驶舱 · 当前进度第{now}章{title}\n")
    flag = lambda b: "✅" if b else "⬜"
    print(f"  {flag(st['drafted'])} 成稿　{flag(st['audited'])} 审计　"
          f"{flag(st['extracted'])} 抽取　{flag(st['applied'])} 回写\n")

    # 推断下一步：沿 SOP 找第一个缺的环节
    path = st.get("path", f"章节/第{now:03d}章-*.md")
    if not st["drafted"]:
        nxt = f"写正文：nv start <出场角色> --at {now}　→ 存到 章节/第{now:03d}章-标题.md"
    elif not st["audited"]:
        nxt = f"审计本章：nv audit {path} --at {now}　（再跑 nv validate --at {now} 查硬错）"
    elif not st["extracted"]:
        nxt = f"抽取状态变更：nv archive {path}"
    elif not st["applied"]:
        nxt = f"复核并回写：nv diff {now}　→　nv apply {now} [--accept 类]"
    else:
        nxt = (f"本章闭环已完成。开下一章：nv start <出场角色> --at {now+1}\n"
               f"       （并更 进度.md；阶段性可 nv index 重建索引、nv sweep 巡检）")
    print(f"👉 建议下一步：\n   {nxt}\n")

    # 顺带提醒
    print("— 顺带提醒 —")
    debt = open_debt()
    if debt is not None:
        print(f"  · 未关闭质量债务 {debt} 条（nv issues list --status open）"
              + ("　建议先 nv index && nv issues ingest" if debt == 0 else ""))
    else:
        print("  · 索引库未建：nv index && nv issues ingest --at " + str(now))
    overdue = [it for it in validate.check_foreshadow(now) if "逾期" in it["problem"]]
    if overdue:
        print(f"  · 逾期未收伏笔 {len(overdue)} 条（nv foreshadow --at {now}）")
    # 节奏：下一章戏份建议 + 距上个大钩子多少章
    try:
        nxt_ch = now + 1 if st["applied"] else now
        w, _src = pace.weight_of(nxt_ch)
        hmin, hmax = pace.hmin_hmax()
        bigs = validate.big_hook_history(nxt_ch)
        prior = [c for c in bigs if c < nxt_ch]
        if prior:
            gap = nxt_ch - max(prior)
            tag = ("🔴大钩子逾期" if gap >= hmax else "⚠进窗口" if gap >= hmin else "节拍内")
            print(f"  · 节奏：第{nxt_ch}章建议戏份『{w}』；距上个大钩子 {gap} 章（窗口{hmin}-{hmax}）{tag}　nv pace card {nxt_ch}")
        else:
            print(f"  · 节奏：第{nxt_ch}章建议戏份『{w}』；全书尚无大钩子，目标每{hmin}-{hmax}章一个　nv pace card {nxt_ch}")
    except Exception:
        pass
    g = nvlib.conf("style", "genre", "")
    print(f"  · 当前题材：{g or '（未设，nv genre set <题材>）'}")


if __name__ == "__main__":
    main()

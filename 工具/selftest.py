# -*- coding: utf-8 -*-
"""
健康自检 (selftest.py) —— `nv selftest`
=========================================
无 LLM、秒级体检当前项目与工具链是否健康。专治"路径解析错/项目根空/模块导入坏/账本读不到"
这类回归（本机 Git Bash 偶发中文路径损坏尤其需要）。逐项 ✅通过 / ⚠提醒 / ❌失败，advisory。

用法： uv run 工具/selftest.py        （= bash 工具/nv selftest）
"""
import os, sqlite3, sys, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

OK, WARN, BAD = "✅", "⚠️ ", "❌"
_n = {"ok": 0, "warn": 0, "bad": 0}


def line(status, name, detail=""):
    _n["ok" if status == OK else "warn" if status == WARN else "bad"] += 1
    print(f"  {status} {name}" + (f"　{detail}" if detail else ""))


def section(t):
    print(f"\n## {t}")


def main():
    proj = nvlib.project()
    print(f"# 健康自检 · 项目 {proj}\n  工具家目录 {nvlib.TOOL_HOME}")

    # ① 项目根与子目录
    section("① 项目结构")
    if os.path.isdir(proj):
        line(OK, "项目根存在", proj)
    else:
        line(BAD, "项目根不存在", proj + "（nv use 指错了？或目录被移动）")
    for sub in ("设定", "大纲", "章节", "追踪"):
        p = os.path.join(proj, sub)
        line(OK if os.path.isdir(p) else WARN, f"{sub}/", "" if os.path.isdir(p) else "缺失（新书未建或路径错）")

    # ② 模块导入（除 board 需 flask 外全导一遍）
    section("② 模块导入")
    mods = ["ledger", "kg", "audit", "validate", "apply", "indexdb", "context",
            "nextstep", "genre", "tropes", "generator", "learn", "expand", "interact", "pace"]
    for m in mods:
        try:
            __import__(m); line(OK, m + ".py")
        except Exception as e:
            line(BAD, m + ".py", f"导入失败：{e}")
    line(WARN, "board.py", "需 flask，单独 `nv board` 验证（此处跳过）")

    # ③ 知识图谱
    section("③ 知识图谱 kg.db")
    kgp = nvlib.state("kg.db")
    if os.path.exists(kgp):
        try:
            c = sqlite3.connect(kgp)
            ne = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            nr = c.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
            nt = c.execute("SELECT COUNT(*) FROM relations WHERE chapter_start>0 OR chapter_end<9999").fetchone()[0]
            c.close()
            line(OK if ne else WARN, "kg.db", f"实体 {ne}｜关系 {nr}｜带时间态关系 {nt}")
        except Exception as e:
            line(BAD, "kg.db", f"读取失败：{e}")
    else:
        line(WARN, "kg.db 未建", "新书先 nv kg build --source 设定/")

    # ④ 动态账本
    section("④ 动态账本（追踪/）")
    import ledger
    track = os.path.join(proj, "追踪")
    for f in ("伏笔与回收.md", "时间线与季节.md", "事件影响.md", "忘却清单.md", "交互记录.md"):
        p = os.path.join(track, f)
        if os.path.exists(p):
            line(OK, f, f"{len(ledger.read_table(p))} 行")
        else:
            line(WARN, f, "不存在（可选账本）")
    line(OK, "实体分片", f"{len(ledger.load_entities())} 档")

    # ⑤ 题材 / 套路 / 结构（工具家目录共用资源）
    section("⑤ 题材·套路·结构")
    import genre
    g = genre.current_genre()
    gp = genre.preset_path(g) if g else ""
    line(OK if (g and os.path.exists(gp)) else WARN, "当前题材", f"{g or '未设'}" + ("" if (g and os.path.exists(gp)) else "（预设缺失/未设，nv genre set）"))
    for d, label in (("genres", "题材预设"), ("tropes", "套路库"), ("structures", "结构模板")):
        dp = os.path.join(nvlib.TOOL_HOME, d)
        cnt = len([x for x in os.listdir(dp) if x.endswith(".md")]) if os.path.isdir(dp) else 0
        line(OK if cnt else WARN, label, f"{cnt} 个")

    # ⑥ 校验器（无 LLM 跑一遍不崩）
    section("⑥ 确定性校验器")
    try:
        import validate
        now = validate.now_chapter()
        issues = (validate.check_chapters(now) + validate.check_foreshadow(now)
                  + validate.check_memory(now) + validate.check_timeline(now) + validate.check_alias())
        line(OK, "validate 跑通", f"截至第{now}章，{len(issues)} 条 issue")
    except Exception as e:
        line(BAD, "validate", f"崩溃：{e}")

    # ⑦ 派生索引库（重建一次）
    section("⑦ 派生索引库")
    try:
        import indexdb
        c = indexdb.conn()
        nc = c.execute("SELECT COUNT(*) FROM chapters").fetchone()[0]
        ni = c.execute("SELECT COUNT(*) FROM audit_issues").fetchone()[0]
        c.close()
        line(OK, "novel_index.db", f"chapters {nc}｜audit_issues {ni}（nv index 重建）")
    except Exception as e:
        line(WARN, "novel_index.db", f"未建或读取失败：{e}（nv index）")

    # ⑧ 章节
    section("⑧ 章节")
    try:
        import validate
        files = validate.chapter_files()
        if files:
            mx = files[-1][0]
            miss = sorted(set(range(1, mx + 1)) - {x[0] for x in files})
            line(OK if not miss else WARN, "章节连续", f"共 {len(files)} 章，最新第{mx}章" + (f"，缺 {len(miss)} 章" if miss else ""))
        else:
            line(WARN, "章节", "暂无正文（新书未开写）")
    except Exception as e:
        line(BAD, "章节", f"读取失败：{e}")

    # ⑨ 人物深度 / 互动
    section("⑨ 人物深度·互动")
    for f in ("interaction.md", "人物深度.md"):
        line(OK if os.path.exists(os.path.join(nvlib.TOOL_HOME, f)) else WARN, f,
             "" if os.path.exists(os.path.join(nvlib.TOOL_HOME, f)) else "缺失")
    try:
        import interact, ledger as L
        prot = L.protagonist()
        pa = interact.persona(prot)
        has_core = any(pa.get(k) for k in ("facade", "core", "moral", "selflogic", "hidden"))
        line(OK if has_core else WARN, f"主角内核（{prot}）",
             "已填深度字段" if has_core else "人物卡缺深度字段，可 nv expand 内核 补")
    except Exception as e:
        line(WARN, "人物内核", f"检查失败：{e}")

    # ⑩ 项目指针·防串库（治本会话踩过的坑：指针指错书/相对指针孤儿/工具目录孤儿书/kg 串库）
    section("⑩ 项目指针·防串库")
    TH = nvlib.TOOL_HOME
    ptr = os.path.join(TH, ".current_project")
    if os.path.exists(ptr):
        raw = open(ptr, encoding="utf-8").read().strip()
        if not os.path.isabs(raw):
            line(WARN, "项目指针为相对路径", f"'{raw}' 会相对工具目录解析成孤儿——nv use 请用绝对路径")
        elif os.path.abspath(raw) != proj:
            line(WARN, "指针≠当前解析项目", f"指针={raw}；当前={proj}（NV_PROJECT 覆盖了？确认在写哪本书）")
        else:
            line(OK, "项目指针一致", raw)
    else:
        line(WARN, "无 .current_project", "用默认项目；多书时建议 nv use 明确切书")
    orphans = []
    for d in os.listdir(TH):
        dp = os.path.join(TH, d)
        if os.path.isdir(dp) and any(os.path.isdir(os.path.join(dp, s)) for s in ("设定", "章节", ".nv")):
            orphans.append(d)
    line(WARN if orphans else OK, "工具目录无孤儿书",
         "" if not orphans else f"疑似误写在工具家目录内的书：{orphans}（nv new --dir 用了相对路径？移到项目根或删）")
    try:
        import ledger as _L2
        prot = _L2.protagonist()
        if os.path.exists(kgp) and prot:
            okk = _L2.kg_known(prot)
            line(OK if okk else WARN, "kg 与本书一致",
                 f"主角「{prot}」已在 kg" if okk else f"主角「{prot}」不在 kg.db——kg 可能属于别的书/过期，nv kg build")
    except Exception as e:
        line(WARN, "串库检测", f"跳过：{e}")

    # 汇总
    print(f"\n# 体检结果：{OK}{_n['ok']}　{WARN}{_n['warn']}　{BAD}{_n['bad']}")
    if _n["bad"]:
        print("→ 有 ❌，请先修（多半是路径/导入问题；本机注意 bash 中文参数损坏，用 nv 入口）。")
    elif _n["warn"]:
        print("→ ⚠ 多为'尚未建/可选'，新书或未到该步可忽略。")
    else:
        print("→ 全绿，工具链健康。")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        print("\n❌ selftest 自身崩溃——可能项目根解析失败。检查 nv where / config.toml。")

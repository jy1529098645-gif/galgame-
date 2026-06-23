# -*- coding: utf-8 -*-
"""
设定深化 (expand.py) —— `nv expand`，给任意已有书增量加深世界/势力/群像/历史/伏笔
================================================================================
读当前项目已有设定作锚点，**增量长出更多深度**(新势力/新史事/新群像/新地理/新伏笔)，
贴合现有世界与当前题材语域。产物落 `设定/_扩展/<方面>-<时间>.md`(**Derived·待你核对合并**)，
**不覆盖 canon**——你看过满意再并进 设定/世界观.md、设定/人物.md、追踪/伏笔与回收.md。

子命令(方面)：
  世界 / 势力 / 历史 / 群像 / 内核 / 地理 / 伏笔 / 谜团

用法：
  uv run --with openai 工具/expand.py 群像 --n 8 --note "补强反派阵营与中立灰色角色"
  uv run --with openai 工具/expand.py 历史 --n 10
  uv run --with openai 工具/expand.py 势力 --n 3 --project H:/小说/新书-剑骨   # 配合 nv --project
"""
import argparse, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib, genre, ledger  # noqa: E402
ROOT = nvlib.project()
OUT = os.path.join(ROOT, "设定", "_扩展")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

SYS = ("你是世界观架构师+群像设计师。在【已有设定】基础上**增量扩展**，新内容必须与既有世界自洽、"
       "不与已存在的设定冲突、不重复已有的人/势力/事件；严格贴合题材语域与禁词；只输出 Markdown 正文。")

_client = _model = None


def chat(sysp, user, temp=0.75):
    return nvlib.chat(_client, _model, sysp, user, temperature=temp)


def read_clip(rel, n=4000):
    p = os.path.join(ROOT, rel)
    return open(p, encoding="utf-8").read()[:n] if os.path.exists(p) else ""


def existing_names():
    """已有实体/角色名，避免重复。"""
    names = set()
    for s in ledger.load_entities():
        names.add(s["short"])
    p = os.path.join(ROOT, "设定", "人物.md")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            m = re.match(r"##\s*(.+?)[（(]", line)
            if m:
                names.add(m.group(1).strip())
    return sorted(n for n in names if n)


def anchor_ctx():
    gname, gtext = genre.load_preset()
    world = read_clip("设定/世界观.md", 5000)
    return (f"【当前题材】{gname}\n【题材语域/禁词(必须贴合)】\n{gtext[:1800]}\n\n"
            f"【已有世界观(锚点，新内容须自洽)】\n{world}\n\n"
            f"【已存在的人/实体(勿重复)】\n{', '.join(existing_names()) or '（无）'}")


def expand(aspect, n, note):
    global _client, _model
    cfg = nvlib.load_keys()
    _client, _model = nvlib.client_for(cfg, nvlib.conf("models", "writer", "deepseek"))
    ctx = anchor_ctx()
    extra = f"\n【本次方向】{note}" if note else ""
    print(f"# nv expand {aspect}（+{n}）· 项目 {ROOT}\n  模型 {_model}（增量·Derived 待合并）\n")

    body = ""
    if aspect == "群像":
        # 先列花名册再并发逐人扩写
        roster_raw = chat("只输出 JSON。", ctx + extra +
                          f'\n\n设计 {n} 个**新增**角色(跨势力、与现有世界自洽、勿与已存在角色重名)，'
                          '严格输出 JSON：{"characters":[{"name":"","role":"对手/盟友/灰色/群像","faction":"","rel":"与主角关系/作用"}]}')
        roster = (nvlib.extract_json(roster_raw, kind="object") or {}).get("characters", [])[:n]
        def cardp(c):
            return (ctx + f"\n\n为**新增**角色【{c.get('name')}】({c.get('role')}/{c.get('faction')}/{c.get('rel')})"
                    f"写完整人物卡，字段名与内容同一行：\n`## {c.get('name')}（{c.get('role')}）`"
                    "\n`- 外貌：<一两句抓辨识度>`\n`- 行为逻辑：<一句>`\n`- 当前目标：<一句>`"
                    "\n`- 背景：<来历处境>`\n`- 声口：<说话特征>`\n与已有世界/势力自洽，勿与既有角色冲突。")
        out = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            fut = {ex.submit(chat, SYS, cardp(c)): c.get("name", f"角色{i}") for i, c in enumerate(roster)}
            for f in as_completed(fut):
                out[fut[f]] = f.result(); print(f"  ✓ {fut[f]}")
        body = "\n\n".join(out.get(c.get("name", f"角色{i}"), "") for i, c in enumerate(roster))
        merge_to = "设定/人物.md"
    elif aspect == "内核":
        names = existing_names()[:max(1, n)]
        def corep(nm):
            return (ctx + f"\n\n为已有角色【{nm}】补一段**深度内核**(不改其已定外貌/经历，只补心理层，与现有设定自洽)："
                    "公开人设(外人眼中) / 真实内核(实际是什么样·可与公开错位) / 善恶错位(表善实恶·表恶实善·灰·名实相符 择一) / "
                    "自我逻辑(从他自己角度他为何没错) / 隐藏目标 / 底线。**不脸谱化**——反派有可信理由、好人有阴影。"
                    f"用 `## {nm}` 起头，字段名与内容同一行(`- 公开人设：…` 等)。")
        out = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            fut = {ex.submit(chat, SYS, corep(nm)): nm for nm in names}
            for f in as_completed(fut):
                out[fut[f]] = f.result(); print(f"  ✓ {fut[f]}")
        body = "\n\n".join(out.get(nm, "") for nm in names)
        merge_to = "设定/人物.md（把各字段并进对应角色卡）"
    elif aspect == "伏笔":
        body = chat(SYS, ctx + extra + f"\n\n只输出 markdown 表格【数据行】(不要表头)：{n} 条**新增**伏笔"
                    "(挂到现有势力/角色/历史/谜团，勿与已有重复)，格式 `| Fxxx | 内容 | ch? | 主线后期 | 进行中 | 关联 |`。"
                    "ID 请用 Fnew1.. 占位(合并时我再重排)。")
        merge_to = "追踪/伏笔与回收.md"
    elif aspect == "势力":
        body = chat(SYS, ctx + extra + f"\n\n新增 {n} 个**势力/组织**，每个深档案：由来/目标/手段/底牌/内部矛盾/与既有势力恩怨/与主角关系。"
                    "用 `## 势力名` 分节。与现有格局自洽、形成新张力。")
        merge_to = "设定/世界观.md（势力概览）或 设定/势力/"
    elif aspect == "历史":
        body = chat(SYS, ctx + extra + f"\n\n往历史年表**补 {n} 个**塑造当下格局的过去大事件(勿与已有重复)，"
                    "每条:时代、事件、后果、给现在留的钩子。要与已有历史/势力因果衔接。")
        merge_to = "设定/世界观.md（历史大事件年表）"
    elif aspect == "地理":
        body = chat(SYS, ctx + extra + f"\n\n新增/细化 {n} 个**地理区域/关键地点**：风土、势力归属、危险、可发生的剧情。与现有地图自洽。")
        merge_to = "设定/世界观.md（地理与区域）"
    elif aspect == "谜团":
        body = chat(SYS, ctx + extra + "\n\n**加深中心谜团**：在不推翻已有设定的前提下，往世界'真相裂缝'里再补一层(线索/分歧/代价/可揭示的节点)，"
                    "并给出可在正文里逐步释放的钩子序列。")
        merge_to = "设定/世界观.md（核心谜团）"
    elif aspect == "世界":
        body = chat(SYS, ctx + extra + "\n\n对整个世界做一次**深化补强**：挑现有设定里最单薄的 3~5 处，各补一层细节与机制，指出补在哪、为何。")
        merge_to = "设定/世界观.md"
    else:
        sys.exit(f"未知方面：{aspect}。可选：世界/势力/历史/群像/内核/地理/伏笔/谜团")

    if not body or body.startswith("__ERROR__"):
        print(f"生成失败：{body}"); return
    os.makedirs(OUT, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    fp = os.path.join(OUT, f"{aspect}-{stamp}.md")
    head = (f"# 设定深化提案 · {aspect}（+{n}）· Derived 待合并\n\n"
            f"> {stamp}｜锚定当前世界增量生成。**核对后并入 {merge_to}**；不自动覆盖 canon。\n\n")
    open(fp, "w", encoding="utf-8").write(head + body.strip() + "\n")
    print(body)
    print(f"\n✅ 已落 → {fp}（Derived）")
    print(f"   核对满意后并入 {merge_to}；群像并入后 nv kg build --source 设定/ 更新图谱。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("aspect", help="世界/势力/历史/群像/内核/地理/伏笔/谜团")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--note", default="", help="本次扩展方向(可选)")
    a = ap.parse_args()
    expand(a.aspect, a.n, a.note)


if __name__ == "__main__":
    main()

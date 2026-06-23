# -*- coding: utf-8 -*-
"""
合法拆文迭代 (learn.py) —— `nv learn`，从语料提炼套路/文风规律(不存转发全文)
==========================================================================
对【本地已持有的公开许可数据集 或 你自己合法持有的书/拆文报告】做**只读分析**，用 LLM 提炼
该题材的高频套路/爽点/结构/语域规律，产出对 `工具/tropes/<题材>.md` 与题材文风预设的
**Derived 增补建议**（落 `工具/_learn/`，待你核对后再手动合并——绝不自动覆盖库）。

合法边界（重要）：
- 本工具**只读你本地已合法获取的数据**，不联网下载、不在仓库存储或转发任何小说全文。
- 提炼的是**模式/套路/结构（事实）**，不是受版权保护的表达；输出里不应出现成段原文。
- 适配的数据形态：
  · WebNovelBench 之类的【章节→梗概对】(JSON/JSONL，arXiv:2505.14818)；
  · MNBVC / CBook 等公开语料的【本地样本】(纯文本/JSONL)；
  · 本工具链 `story-long-analyze` 产出的 `拆文库/<书>/` 报告（Markdown）。

子命令：
  distill <路径> --genre <题材> [--sample N] [--field 字段名]
      读路径(文件/目录)，抽样 N 条，提炼套路规律 → 建议落 工具/_learn/

用法：
  uv run --with openai 工具/learn.py distill ./拆文库/某爆款 --genre 东方玄幻 --sample 30
  uv run --with openai 工具/learn.py distill ./webnovelbench.jsonl --genre 西方奇幻 --field synopsis
"""
import argparse, glob, json, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import nvlib  # noqa: E402

OUT = os.path.join(HERE, "_learn")
MAXLEN = 1200   # 每条样本只取前 N 字，避免读入/留存成段全文

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def _clip(s):
    s = (s or "").strip().replace("\n", " ")
    return s[:MAXLEN]


def gather(path, field, sample):
    """从文件/目录收集'梗概/摘要'类短文本，每条截断；只取样本不收全文。返回 [str]。"""
    items = []
    paths = []
    if os.path.isdir(path):
        for ext in ("*.jsonl", "*.json", "*.md", "*.txt"):
            paths += glob.glob(os.path.join(path, "**", ext), recursive=True)
    else:
        paths = [path]
    for p in sorted(paths):
        try:
            if p.endswith(".jsonl"):
                for line in open(p, encoding="utf-8", errors="ignore"):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    v = o.get(field) or o.get("synopsis") or o.get("summary") or o.get("梗概") or ""
                    if v:
                        items.append(_clip(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)))
            elif p.endswith(".json"):
                o = json.load(open(p, encoding="utf-8", errors="ignore"))
                seq = o if isinstance(o, list) else o.get("data", [])
                for e in seq:
                    if isinstance(e, dict):
                        v = e.get(field) or e.get("synopsis") or e.get("summary") or e.get("梗概") or ""
                        if v:
                            items.append(_clip(v))
            else:  # md/txt：当作拆文报告/摘要，整文件截一段（拆文报告本就是分析非原文）
                items.append(_clip(open(p, encoding="utf-8", errors="ignore").read()))
        except Exception as e:
            print(f"  ⚠ 跳过 {os.path.basename(p)}：{e}")
        if len(items) >= sample:
            break
    return items[:sample]


def distill(path, genre, sample, field):
    if not os.path.exists(path):
        sys.exit(f"路径不存在：{path}")
    items = gather(path, field, sample)
    if not items:
        sys.exit("没读到可分析的梗概/摘要文本。检查 --field（默认试 synopsis/summary/梗概）或路径。")
    print(f"📚 读入 {len(items)} 条样本（每条≤{MAXLEN}字，仅梗概/摘要，不留存全文）…")
    corpus = "\n\n".join(f"[样本{i+1}] {t}" for i, t in enumerate(items))
    sysp = ("你是网文研究员。下面是某题材若干作品的【梗概/摘要】(非原文)。请**只提炼模式**，"
            "绝不复述或引用成段原文。产出对该题材『套路库』的增补建议。")
    user = (f"题材：{genre}\n\n【样本梗概集】\n{corpus}\n\n"
            "请输出 Markdown：\n"
            "## 高频套路（按出现频次排，每条：一句话/爽点类型/常见桥段/反套路避坑）\n"
            "## 高频开局与钩子模式\n## 常见节奏与卷结构观察\n## 语域/高频意象词（可补进文风预设）\n"
            "## 对现有套路库的具体增补建议（可直接粘进 工具/tropes/" + genre + ".md 的条目）\n"
            "全程中文，落到具体，不要出现原文摘录。")
    cfg = nvlib.load_keys()
    client, model = nvlib.client_for(cfg, nvlib.conf("models", "reporter", "openai"))
    print(f"🔬 用 {model} 提炼规律…")
    out = nvlib.chat(client, model, sysp, user, temperature=0.4)
    if not out or out.startswith("__ERROR__"):
        print(f"提炼失败：{out}"); return
    os.makedirs(OUT, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    fp = os.path.join(OUT, f"{genre}-{stamp}.md")
    head = (f"# 拆文提炼建议 · {genre}（Derived·待核对合并）\n\n"
            f"> 来源：{path}（{len(items)} 条样本只读分析）｜{stamp}\n"
            f"> **这是模式提炼，非原文。核对后手动合并进 工具/tropes/{genre}.md 或 genres/{genre}.md，不自动入库。**\n\n")
    open(fp, "w", encoding="utf-8").write(head + out.strip() + "\n")
    print(out)
    print(f"\n✅ 建议已落 → {fp}")
    print(f"   核对后并入 工具/tropes/{genre}.md（套路）或 工具/genres/{genre}.md（语域/意象）。")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("distill")
    d.add_argument("path", help="本地数据集文件/目录 或 拆文库报告目录")
    d.add_argument("--genre", required=True)
    d.add_argument("--sample", type=int, default=30)
    d.add_argument("--field", default="synopsis", help="JSON 中梗概字段名（默认试 synopsis/summary/梗概）")
    a = ap.parse_args()
    if a.cmd == "distill":
        distill(a.path, a.genre, a.sample, a.field)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""
三人编剧议事会 (council.py)
--------------------------------
让 DeepSeek、GPT、Claude 三方协作推演小说剧情。

协作流程（顺序传递，真·商量）：
  1) DeepSeek（脑洞官）：基于设定，抛出 2-3 个剧情走向提案
  2) GPT（逻辑官）：审查 DeepSeek 的提案，挑漏洞、补合理性、提改进
  3) Claude（主笔/主持，即 Claude Code 本体）：读完两边的记录后综合定稿

本脚本负责第 1、2 步：调用 DeepSeek 和 GPT，把它们的发言写成一份
议事记录 Markdown。之后由 Claude 读取该记录完成第 3 步。

用法：
  uv run --with openai council.py --task "推演第3章之后的剧情走向" \
      --context 设定/人物.md 设定/人物关系.md 大纲/总纲.md

  # 不传 --context 时只用 --task 文本。
"""

import argparse
import os
import sys
import time

# 让 Windows 控制台也能正常输出中文
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402  项目感知路径
PROJECT_ROOT = nvlib.project()
RECORD_DIR = nvlib.ppath("议事记录")   # 产物随书：<project>/议事记录


def load_keys():
    """从 .keys.env 读取配置（简单的 KEY=VALUE 解析）。"""
    cfg = {}
    path = os.path.join(HERE, ".keys.env")
    if not os.path.exists(path):
        sys.exit(f"找不到配置文件：{path}")
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
    return cfg


def check_key(cfg, name, placeholder):
    val = cfg.get(name, "")
    if not val or val == placeholder:
        return None
    return val


def read_context(paths):
    """把若干设定/大纲文件拼成上下文。路径相对项目根目录解析。"""
    chunks = []
    for p in paths or []:
        full = p if os.path.isabs(p) else os.path.join(PROJECT_ROOT, p)
        if os.path.exists(full):
            with open(full, "r", encoding="utf-8") as f:
                chunks.append(f"### 文件：{p}\n{f.read()}")
        else:
            chunks.append(f"### 文件：{p}\n（未找到，跳过）")
    return "\n\n".join(chunks) if chunks else "（本次未提供设定文件）"


def call_model(api_key, base_url, model, system, user, label):
    """调用一个 OpenAI 兼容模型，返回正文文本。失败则返回错误说明。"""
    from openai import OpenAI
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=120)
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.9,
        )
        return resp.choices[0].message.content
    except Exception as e:
        return f"⚠️ {label} 调用失败：{e}"


DEEPSEEK_SYSTEM = (
    "你是小说创作议事会里的『脑洞官』。你的职责是基于给定的世界观、人物和"
    "人物关系，大胆提出 2-3 个不同方向的剧情走向（每个走向给个小标题 + 3-5 句"
    "说明，点明关键人物的动机与冲突）。鼓励出人意料但仍符合人物逻辑的转折。"
    "只输出中文。不要写正文，只给走向方案。"
)

GPT_SYSTEM = (
    "你是小说创作议事会里的『逻辑官』。下面会给你『脑洞官』提出的几个剧情走向，"
    "以及世界观/人物设定。你的职责是：①逐个评审每个走向的合理性，指出与设定或"
    "人物逻辑冲突的漏洞；②给出修补建议；③如果都不够好，补充你自己的 1 个走向。"
    "保持犀利、具体。只输出中文。"
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, help="本次要议事的题目，如『推演第N章之后的剧情』")
    ap.add_argument("--context", nargs="*", default=[], help="设定/大纲文件路径（相对项目根目录）")
    args = ap.parse_args()

    cfg = load_keys()
    ds_key = check_key(cfg, "DEEPSEEK_API_KEY", "your_deepseek_key_here")
    oa_key = check_key(cfg, "OPENAI_API_KEY", "your_openai_key_here")
    if not ds_key and not oa_key:
        sys.exit("❌ 两个 key 都还没填。请编辑 工具/.keys.env 后重试。")

    context = read_context(args.context)
    print(f"📋 议题：{args.task}")
    print(f"📎 已加载设定文件 {len(args.context)} 个\n")

    # ---- 第 1 步：DeepSeek 脑洞官提案 ----
    if ds_key:
        print("🐋 DeepSeek（脑洞官）思考中…")
        ds_user = f"【世界观与人物设定】\n{context}\n\n【议题】\n{args.task}\n\n请提出 2-3 个剧情走向。"
        ds_out = call_model(ds_key, cfg.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                            cfg.get("DEEPSEEK_MODEL", "deepseek-chat"),
                            DEEPSEEK_SYSTEM, ds_user, "DeepSeek")
    else:
        ds_out = "（未配置 DeepSeek key，跳过脑洞官环节）"
    print("✅ DeepSeek 完成\n")

    # ---- 第 2 步：GPT 逻辑官评审 ----
    if oa_key:
        print("🧠 GPT（逻辑官）评审中…")
        oa_user = (f"【世界观与人物设定】\n{context}\n\n【议题】\n{args.task}\n\n"
                   f"【脑洞官 DeepSeek 提出的走向】\n{ds_out}\n\n请评审上述走向并给出建议。")
        oa_out = call_model(oa_key, cfg.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
                            cfg.get("OPENAI_MODEL", "gpt-4o"),
                            GPT_SYSTEM, oa_user, "GPT")
    else:
        oa_out = "（未配置 OpenAI key，跳过逻辑官环节）"
    print("✅ GPT 完成\n")

    # ---- 写议事记录 ----
    os.makedirs(RECORD_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(c for c in args.task if c.isalnum() or c in "（）()-_ 　")[:30].strip()
    out_path = os.path.join(RECORD_DIR, f"{stamp}-{safe}.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(f"# 议事记录：{args.task}\n\n")
        f.write(f"> 时间：{stamp}　设定文件：{', '.join(args.context) or '无'}\n\n")
        f.write("## 🐋 DeepSeek（脑洞官）提案\n\n")
        f.write(ds_out + "\n\n")
        f.write("## 🧠 GPT（逻辑官）评审\n\n")
        f.write(oa_out + "\n\n")
        f.write("## ✍️ Claude（主笔/主持）定稿\n\n")
        f.write("（待 Claude 读取本记录后补充：综合两边意见，拍板剧情并写成正文/细纲）\n")

    print(f"📝 议事记录已写入：{out_path}")
    print("\n下一步：把这个文件路径发给 Claude（或直接说『读议事记录定稿』），由我综合定稿。")


if __name__ == "__main__":
    main()

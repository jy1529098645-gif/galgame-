# -*- coding: utf-8 -*-
"""
题材/文风系统 (genre.py) —— 让工具链不绑死一本书、一种风格
==========================================================
工具/genres/<题材>.md 是一套套"完美契合该题材"的文风预设：腔调/语域词库(该用·禁用)/
意象库/节奏与爽点结构/章尾钩子/反AI味/示范段。写作与审计都按【当前选定题材】的预设走。

config.toml [style] genre 记录当前题材。audit 文风审计、context 写作包都会读它。

子命令：
  list                 列出 工具/genres/ 下所有题材预设
  show [题材]          打印某题材预设（缺省=当前 config 选定）
  set  <题材>          把当前题材写进 config.toml（写作/审计随之切换）
  add  <题材> [--desc "一句话定位"]   让 LLM 按模板起草新题材预设（Derived，落盘后自己精修）
  current              打印当前选定题材

用法：
  uv run 工具/genre.py list
  uv run 工具/genre.py set 东方玄幻
  uv run 工具/genre.py add 星际机甲 --desc "硬核太空歌剧，冷峻工业感，强调战术与机甲操作"
"""
import argparse, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import nvlib  # noqa: E402

GENRES = os.path.join(HERE, "genres")
CONFIG = os.path.join(HERE, "config.toml")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def available():
    if not os.path.isdir(GENRES):
        return []
    return sorted(f[:-3] for f in os.listdir(GENRES) if f.endswith(".md"))


def preset_path(name):
    return os.path.join(GENRES, f"{name}.md")


def current_genre():
    """本书当前题材：优先 <project>/.nv/genre.txt（每书各记），否则 config[style]默认。"""
    gf = nvlib.state("genre.txt")
    if os.path.exists(gf):
        v = open(gf, encoding="utf-8").read().strip()
        if v:
            return v
    return nvlib.conf("style", "genre", "") or ""


def load_preset(name=None):
    """返回 (题材名, 预设文本)；name 缺省取当前选定；找不到返回 (name, '')。"""
    name = name or current_genre()
    if not name:
        return "", ""
    p = preset_path(name)
    if os.path.exists(p):
        return name, open(p, encoding="utf-8").read()
    return name, ""


# ---------- 当前题材：每本书各记一份 <project>/.nv/genre.txt ----------
def set_genre(name):
    if not os.path.exists(preset_path(name)):
        print(f"⚠ 还没有 工具/genres/{name}.md。先 `nv genre add {name}` 起草，或检查拼写。")
        print(f"  现有题材：{available()}")
        return
    gf = nvlib.state("genre.txt")
    open(gf, "w", encoding="utf-8").write(name + "\n")
    print(f"✅ 本书题材 → {name}（记于 {gf}）")
    print("   写作/审计/context 将按此题材的文风预设走。")


def cmd_list():
    items = available()
    cur = current_genre()
    if not items:
        print("（工具/genres/ 下还没有预设。用 `nv genre add <题材>` 起草。）"); return
    print("# 题材文风预设\n")
    for n in items:
        mark = "  ← 当前" if n == cur else ""
        first = ""
        for l in open(preset_path(n), encoding="utf-8"):
            if l.strip() and not l.startswith("#"):
                first = l.strip()[:50]; break
        print(f"- **{n}**{mark}　{first}")
    print(f"\n当前选定：{cur or '（未设，用 nv genre set <题材>）'}")


def cmd_show(name):
    name, txt = load_preset(name)
    if not txt:
        print(f"找不到题材预设：{name}　现有：{available()}"); return
    print(txt)


def cmd_add(name, desc):
    os.makedirs(GENRES, exist_ok=True)
    if os.path.exists(preset_path(name)):
        print(f"⚠ 工具/genres/{name}.md 已存在。要重写请先删除或改名。"); return
    sysp = nvlib.load_prompt("genre_draft") or (
        "你是网文文风架构师。为给定题材产出一套【完美契合该题材】的文风预设，"
        "供长篇小说写作与审计共用。必须落到可执行的细节，不要空话。")
    template = open(preset_path("__模板__"), encoding="utf-8").read() if os.path.exists(
        preset_path("__模板__")) else ""
    refs = [n for n in available() if not n.startswith("__")]
    sample = ""
    if refs:
        sample = "\n\n【参考·已有题材预设的结构与颗粒度（照此深度，但内容要切合新题材）】\n" + \
                 open(preset_path(refs[0]), encoding="utf-8").read()[:2600]
    user = (f"题材：{name}\n定位：{desc or '（未给，请你按题材常识定位）'}\n\n"
            f"请按以下小节产出 Markdown 预设：题材定位与基调／视角与人称惯例／叙事腔调／"
            f"句子节奏／语域·词汇库（✅该用 与 ❌禁用 两栏表格，禁用要列出会出戏的他题材词）／"
            f"意象与场景库／爽点结构与节奏配方／章尾钩子风格／反AI味与本题材专属违和／"
            f"示范段（150-250字，定调）。{sample}")
    cfg = nvlib.load_keys()
    client, model = nvlib.client_for(cfg, nvlib.conf("models", "reporter", "openai"))
    print(f"🪶 调用 {model} 起草「{name}」文风预设…")
    txt = nvlib.chat(client, model, sysp, user, temperature=0.7)
    if not txt or txt.startswith("__ERROR__"):
        print(f"起草失败：{txt}"); return
    header = f"# 文风预设 ——【{name}】\n\n> 定位：{desc or '（待补）'}\n> Derived：LLM 起草，**请自己精修**后再用于写作/审计。\n\n"
    open(preset_path(name), "w", encoding="utf-8").write(header + txt.strip() + "\n")
    print(f"✅ 已落盘 → 工具/genres/{name}.md（Derived，建议精修）")
    print(f"   切换：nv genre set {name}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sh = sub.add_parser("show"); sh.add_argument("name", nargs="?", default=None)
    st = sub.add_parser("set"); st.add_argument("name")
    ad = sub.add_parser("add"); ad.add_argument("name"); ad.add_argument("--desc", default="")
    sub.add_parser("current")
    a = ap.parse_args()
    if a.cmd == "list": cmd_list()
    elif a.cmd == "show": cmd_show(a.name)
    elif a.cmd == "set": set_genre(a.name)
    elif a.cmd == "add": cmd_add(a.name, a.desc)
    elif a.cmd == "current": print(current_genre() or "（未设）")


if __name__ == "__main__":
    main()

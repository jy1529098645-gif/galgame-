# -*- coding: utf-8 -*-
"""
角色互动·分级分情况 (interact.py) —— `nv interact`
====================================================
把 kg 关系的【强度等级(-5..+5，带时间态)】×【当前情况(公开/私下/危机/有第三者)】翻译成
**可直接指导对话与相处**的互动卡：等级基调、类型修正、称呼指引、能说/不能说、潜台词、各人声口。
让"谁跟谁怎么说话"随关系与场合变化，不千篇一律。分级标准见 工具/interaction.md。

子命令：
  card <A> <B> [--at N] [--scene 公开|私下|危机|第三者|日常] [--llm]   两人互动卡(--llm 出范例对话)
  pairs <角色...> [--at N] [--scene …]                              在场角色两两互动指引(供注入)

用法：
  uv run --with openai 工具/interact.py card 莱 苏璃 --at 82 --scene 私下 --llm
  uv run 工具/interact.py pairs 莱 艾德 卡恩 --at 82
"""
import argparse, itertools, os, re, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib, ledger  # noqa: E402
ROOT = nvlib.project()
KG_DB = nvlib.state("kg.db")

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

POS = {5: ("生死之交/挚爱", "无话不谈、舍命相护，不设防(除最深秘密)"),
       4: ("至交/深爱", "袒露心事、互相托付"),
       3: ("熟识友善", "日常自在、有默契，核心秘密保留"),
       2: ("相熟同伴", "客气中有默契，私事浅尝"),
       1: ("点头之交/初识好感", "客套试探，多观察少交底"),
       0: ("陌生/中立", "公事公办、礼貌疏离，只给必要信息")}
NEG = {-1: ("不和/提防", "话里带刺、保持距离"),
       -2: ("竞争/嫌隙", "明争暗斗、表面客套，绵里藏针"),
       -3: ("敌对", "敌意明显、针锋相对"),
       -4: ("仇敌", "势不两立，一开口即对峙/威胁"),
       -5: ("死敌/血仇", "杀意，对话即对峙(常以行动代替言语)")}

TYPE_MOD = [
    (("师徒", "师父", "师傅", "师"), "尊卑分明+教导/受教腔(敬畏或叛逆/期许或严苛)"),
    (("父", "母", "兄", "姐", "弟", "妹", "亲", "family", "家"), "家常、不设防，但有代沟/旧账；关心常以唠叨或别扭表达"),
    (("上级", "下级", "隶属", "主从", "主仆", "君臣"), "职级称谓、命令与服从(私交另算)"),
    (("利用", "算计", "合作"), "表面热络、内里盘算；台词与心声分裂(潜台词重)"),
    (("暗恋", "倾慕", "未挑明"), "欲言又止、过度在意细节、回避正题"),
    (("守护", "保护"), "不对等的护持，话里有不说破的牵挂"),
]

SCENES = {
    "公开": "按社会身份『演』、收敛真实关系；秘密关系(盟/恋/敌)要遮掩，台词有双层。",
    "私下": "卸下伪装，真实等级浮现(亲的更亲、敌的更直接)。",
    "危机": "伪装最易崩落——真心暴露(挡刀/失声喊名)或杀意暴露。",
    "第三者": "可能做戏给第三方看；两人间用只有彼此懂的暗号/眼神。",
    "日常": "按真实等级自然相处。",
}


def tier_of(strength):
    s = max(-5, min(5, int(round(strength or 0))))
    return (POS if s >= 0 else NEG)[s]


def type_mod(typ):
    t = typ or ""
    for kws, text in TYPE_MOD:
        if any(k in t for k in kws):
            return text
    return ""


def can_say(strength):
    s = strength or 0
    if s >= 4:
        return "几乎全交底（除最深秘密），不设防"
    if s >= 2:
        return "谈日常与多数想法，核心秘密/底牌保留"
    if s >= 0:
        return "只给表层/必要信息，多观察少交底"
    if s >= -2:
        return "不交底、话中带防备/试探，绵里藏针"
    return "几乎不交底，开口即对峙/威胁"


def kg_relation(a, b, at=None):
    """取 A↔B 关系(任一方向)，按 at 过滤时间态，挑 |strength| 最大的一条。"""
    if not os.path.exists(KG_DB):
        return None
    c = sqlite3.connect(KG_DB)
    a2, b2 = ledger.kg_resolve(a), ledger.kg_resolve(b)
    best = None
    try:
        for src, dst, typ, st, note, cs, ce in c.execute(
                "SELECT src,dst,type,strength,note,chapter_start,chapter_end FROM relations "
                "WHERE (src=? AND dst=?) OR (src=? AND dst=?)", (a2, b2, b2, a2)):
            if at is not None and not (cs <= at <= ce):
                continue
            if best is None or abs(st or 0) > abs(best[3] or 0):
                best = (src, dst, typ, st, note, cs, ce)
    finally:
        c.close()
    return best


_FIELDS = (("声口", "voice"), ("行为逻辑", "logic"), ("当前目标", "goal"),
           ("公开人设", "facade"), ("真实内核", "core"), ("善恶错位", "moral"),
           ("自我逻辑", "selflogic"), ("隐藏目标", "hidden"), ("底线", "limit"),
           ("外貌", "look"), ("背景", "bg"))


def persona(name):
    """从 设定/人物.md 取该角色的声口与【深度字段】(公开人设/真实内核/善恶错位/自我逻辑/隐藏目标/底线)。"""
    p = os.path.join(ROOT, "设定", "人物.md")
    out = {f: "" for _, f in _FIELDS}
    if not os.path.exists(p):
        return out
    cur = None
    canon = ledger.kg_resolve(name)
    for line in open(p, encoding="utf-8").read().splitlines():
        if line.startswith("## ") and not line.startswith("### "):
            head = ledger.short_name(line[3:].lstrip("★ "))
            cur = head if (head == name or head == canon or name in line) else None
        elif cur:
            t = line.strip().lstrip("-* ").strip()
            for key, field in _FIELDS:
                if t.startswith(key) and ("：" in t or ":" in t):
                    out[field] = re.split(r"[:：]", t, 1)[1].strip()
    return out


def core_text(names):
    """在场角色【内核·作者层·防剧透】块：公开人设 vs 真实内核 / 善恶错位 / 自我逻辑 / 隐藏目标。
    供写作时把'表里不一'写出层次——但**别让角色自己说破**。"""
    out = ["## 在场角色·内核（作者层·防剧透，写出表里层次但勿让角色自述）"]
    any_core = False
    for nm in names:
        pa = persona(nm)
        if not any(pa.get(k) for k in ("facade", "core", "moral", "selflogic", "hidden")):
            continue
        any_core = True
        bits = []
        if pa["facade"]:
            bits.append(f"公开人设：{pa['facade']}")
        if pa["core"]:
            bits.append(f"真实内核：{pa['core']}")
        if pa["moral"]:
            bits.append(f"善恶错位：{pa['moral']}")
        if pa["selflogic"]:
            bits.append(f"自我逻辑：{pa['selflogic']}")
        if pa["hidden"]:
            bits.append(f"隐藏目标：{pa['hidden']}")
        if pa["limit"]:
            bits.append(f"底线：{pa['limit']}")
        out.append(f"- **{nm}**：" + "；".join(bits))
    if not any_core:
        return ("## 在场角色·内核\n> （人物卡暂无深度字段。`nv expand 内核` 可给现有角色补"
                "公开人设/真实内核/善恶错位/自我逻辑/隐藏目标。）")
    return "\n".join(out)


def state_line(name, at):
    secs = ledger.load_entities()
    s = ledger.find_entity(secs, name)
    if not s:
        return ""
    body = ledger.slice_body(s["body"], at, keep=1)
    last = [l for l in body.splitlines() if l.strip()]
    return (last[-1].lstrip("- ")[:70]) if last else ""


def pair_summary(a, b, at):
    """一行：A↔B [等级·类型] 能说 / 潜台词 —— 供注入。"""
    rel = kg_relation(a, b, at)
    st = rel[3] if rel else 0
    typ = rel[2] if rel else ""
    name, _ = tier_of(st)
    tm = type_mod(typ)
    sub = "潜台词重" if (tm and ("盘算" in tm or "欲言又止" in tm)) or (st or 0) < 0 else "视情况"
    tag = f"·{typ}" if typ else ""
    return f"- {a} ↔ {b}：[{name}{tag}｜{st:+d}] 能说：{can_say(st)}；{sub}" + (f"（{rel[4]}）" if rel and rel[4] else "")


TRACK_LOG = os.path.join(ROOT, "追踪", "交互记录.md")


def _log_rows():
    """交互记录表行：[章次, 角色A, 角色B, 互动概要, 影响/遗留]。"""
    return ledger.read_table(TRACK_LOG)


def _pair_matches(r, a2, b2):
    if len(r) < 3:
        return False
    return {ledger.kg_resolve(r[1]), ledger.kg_resolve(r[2])} == {a2, b2}


def history_text(a, b, at=None, limit=8):
    """A↔B 的历次交互简记（截至 at），重逢前回顾防走形。"""
    a2, b2 = ledger.kg_resolve(a), ledger.kg_resolve(b)
    rows = [r for r in _log_rows() if _pair_matches(r, a2, b2)]
    rows = [r for r in rows if (at is None or (ledger.chap_num(r[0]) or 0) <= at)]
    rows.sort(key=lambda r: ledger.chap_num(r[0]) or 0)
    if not rows:
        return ""
    out = [f"### {a2} ↔ {b2} 历次交互（截至第{at}章）" if at else f"### {a2} ↔ {b2} 历次交互"]
    for r in rows[-limit:]:
        ch = r[0]
        summ = r[3] if len(r) > 3 else ""
        left = r[4] if len(r) > 4 else ""
        out.append(f"- 第{ledger.chap_num(ch)}章：{summ}" + (f"（遗留：{left}）" if left and left not in ("-", "—", "无") else ""))
    return "\n".join(out)


def pairs_history_text(names, at=None):
    """在场角色两两的历史交互汇总（供 nv start / 写作包注入，重逢前回顾）。"""
    blocks = []
    for a, b in itertools.combinations(names, 2):
        h = history_text(a, b, at)
        if h:
            blocks.append(h)
    if not blocks:
        return ("## 在场角色·历史交互\n> （交互记录账本暂无相关条目。写后 nv archive 抽取 interactions、"
                "nv apply <章> --accept interaction 即可累积。）")
    return "## 在场角色·历史交互（重逢回顾·防走形）\n" + "\n".join(blocks)


def cmd_log(a, b, at):
    h = history_text(a, b, at)
    print(h if h else f"（{a} ↔ {b} 暂无交互记录。追踪/交互记录.md 为空或无此对；写后 nv apply --accept interaction 累积。）")


def pairs_text(names, at=None, scene=""):
    """返回"在场角色两两互动指引"文本块（供 nv start / 写作包注入）。"""
    out = [f"## 在场角色·两两互动指引（按关系等级×情况）"
           + (f"（截至第{at}章）" if at else "") + (f"｜情况：{scene}" if scene else "")]
    if scene and scene in SCENES:
        out.append(f"> 情况修正：{SCENES[scene]}")
    pairs = list(itertools.combinations(names, 2))
    if not pairs:
        return out[0] + "\n（不足两人，无两两互动）"
    for a, b in pairs:
        out.append(pair_summary(a, b, at))
    out.append("> 称呼按等级/场合（私下昵称·公开敬称/职称）；各人保持『声口』勿 OOC；关系演进用 nv kg rel-set。")
    return "\n".join(out)


def cmd_pairs(names, at, scene):
    print(pairs_text(names, at, scene))


def cmd_card(a, b, at, scene, use_llm):
    rel = kg_relation(a, b, at)
    st = rel[3] if rel else 0
    typ = rel[2] if rel else ""
    note = rel[4] if rel else ""
    name, basis = tier_of(st)
    pa, pb = persona(a), persona(b)
    out = [f"# 互动卡 · {a} ↔ {b}{('（截至第'+str(at)+'章）') if at else ''}"
           + (f"｜情况：{scene}" if scene else "")]
    out.append(f"- 关系：{a} —[{typ or '未登记'}, {st:+d}]→ {b}" + (f"　{note}" if note else ""))
    out.append(f"- 等级：**{name}** —— {basis}")
    tm = type_mod(typ)
    if tm:
        out.append(f"- 类型修正：{tm}")
    if scene and scene in SCENES:
        out.append(f"- 情况修正（{scene}）：{SCENES[scene]}")
    out.append(f"- 能说/不能说：{can_say(st)}")
    out.append("- 称呼指引：按等级/场合（私下昵称或直呼名·公开敬称/职称）；具体名号见 kg 别名与关系备注。")
    out.append(f"- 声口：{a}：{pa['voice'] or '（设定/人物.md 未填声口）'}　｜　{b}：{pb['voice'] or '（未填）'}")
    if at:
        sa, sb = state_line(a, at), state_line(b, at)
        if sa or sb:
            out.append(f"- 当下状态：{a}：{sa or '—'}　｜　{b}：{sb or '—'}")
    print("\n".join(out))
    if use_llm:
        print("\n— 范例对话（LLM 生成，仅作手感参考，非正文）—")
        std = open(os.path.join(HERE, "interaction.md"), encoding="utf-8").read()[:1500]
        sysp = ("你是对白教练。据给定两角色的关系等级/类型/情况/声口，写一小段(6~10句)**贴合该等级与场合**"
                "的对手戏对白，体现称呼、潜台词、该说不该说的边界。只输出对白片段，不解释。")
        user = (f"{chr(10).join(out)}\n\n【分级标准摘要】\n{std}\n\n请写这段对白。")
        cfg = nvlib.load_keys()
        cl, mdl = nvlib.client_for(cfg, nvlib.conf("models", "writer", "deepseek"))
        print(nvlib.chat(cl, mdl, sysp, user, temperature=0.8))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("card"); c.add_argument("a"); c.add_argument("b")
    c.add_argument("--at", type=int, default=None); c.add_argument("--scene", default="")
    c.add_argument("--llm", action="store_true")
    p = sub.add_parser("pairs"); p.add_argument("names", nargs="+")
    p.add_argument("--at", type=int, default=None); p.add_argument("--scene", default="")
    lg = sub.add_parser("log", help="看一对角色的历次交互简记(重逢前回顾)")
    lg.add_argument("a"); lg.add_argument("b"); lg.add_argument("--at", type=int, default=None)
    br = sub.add_parser("brief", help="在场角色：内核(作者层) + 历史交互(重逢回顾)，供注入")
    br.add_argument("names", nargs="+"); br.add_argument("--at", type=int, default=None)
    a = ap.parse_args()
    if a.cmd == "card":
        cmd_card(a.a, a.b, a.at, a.scene, a.llm)
    elif a.cmd == "pairs":
        cmd_pairs(a.names, a.at, a.scene)
    elif a.cmd == "log":
        cmd_log(a.a, a.b, a.at)
    elif a.cmd == "brief":
        print(core_text(a.names) + "\n\n" + pairs_history_text(a.names, a.at))


if __name__ == "__main__":
    main()

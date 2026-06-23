# -*- coding: utf-8 -*-
"""
项目生成器 (generator.py) —— `nv new`，深生成全套开书文件
==========================================================
不再"一个文件一次调用单遍成稿"，而是【分层 + 按实体扇出 + 并发】地长出一个庞大自洽的世界：

  Stage1 圣经骨架(JSON)  : 概念/三幕/中心冲突/力量轴/中心谜团/势力清单/区域/纪元  —— 全程喂给每个子调用保自洽
  Stage2 世界·分层展开    : 力量体系 / 地理区域 / 宗教文化经济 / 核心谜团禁忌 / 各势力(史诗档每势力一档)  —— 并发
  Stage3 历史·事件网      : 过去大事件年表(世界纵深) + 当下在效事件 seed
  Stage4 角色群像·扇出    : 花名册(JSON, 跨势力 N 人) → 逐人并发扩写完整卡 → 关系矩阵
  Stage5 大纲            : 总纲 + 分卷(史诗档多卷事件链)
  Stage6 文风 + 伏笔网    : 书级文风 + 互相勾连的伏笔(挂势力/角色/历史)
  Stage7 落盘 + 校验      : 写文件、写 .nv/genre.txt、跑 nv validate

深度档 --depth standard|deep|epic（默认 epic）。并发调用沿用 swarm 的 ThreadPoolExecutor。
生成是 Draft，**务必通读精修**。

用法：
  uv run --with openai 工具/generator.py --genre 东方玄幻 \
     --premise "废柴少年觉醒上古剑灵，背负灭门血仇逆袭修真界" --title 剑骨 --depth epic
"""
import argparse, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib, genre, tropes  # noqa: E402
ROOT = nvlib.project()

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

SYS = ("你是顶尖网文主编+世界观架构师。基于给定题材文风预设、套路、结构与【世界圣经】，"
       "产出**庞大、深入、自洽、可直接开写**的内容：具体到人名/地名/势力/历史/冲突/动机，绝不空话套话；"
       "严格贴合该题材语域与禁词；只输出该部分应有的 Markdown 正文，不要解释、不要代码块包裹。")

# 深度档：势力/角色/历史事件/每卷情节点/伏笔/区域/纪元 数 + 每势力独立档 / 关系矩阵 / 世界百科扇出
DEPTH = {
    "standard": dict(factions=4,  chars=10, history=8,  beats=5,  fore=6,  regions=6,  eras=3, faction_files=False, matrix=False, aspects=False),
    "deep":     dict(factions=6,  chars=18, history=14, beats=6,  fore=10, regions=8,  eras=4, faction_files=False, matrix=True,  aspects=False),
    "epic":     dict(factions=9,  chars=30, history=24, beats=8,  fore=16, regions=10, eras=5, faction_files=True,  matrix=True,  aspects=False),
    # saga = 冰山档：水下设定大到正文用不完（递归下钻 + 世界百科扇出）。慢且贵，配 --scale 可再加码。
    "saga":     dict(factions=16, chars=60, history=50, beats=10, fore=30, regions=18, eras=7, faction_files=True,  matrix=True,  aspects=True),
}

# saga 档额外扇出的"世界百科"——每项一份独立深档（冰山水下部分，宁多勿略）
WORLD_ASPECTS = [
    "神系与信仰", "种族与文化", "异兽图鉴", "奇物·法器·资源", "语言·文字·历法",
    "经济·贸易·货币", "组织·门派·秘党", "重要历史人物", "预言·传说·民间故事", "律法·禁忌·习俗",
]

# 情感线/CP 结构指引（按子串匹配 --cp，决定角色阵营与感情线怎么搭）
CP_GUIDE = {
    "无cp": "不设恋爱主线，主角独立搞事业/查真相，感情戏极弱；把笔墨给对手/伙伴/群像与主线。",
    "无CP": "不设恋爱主线，主角独立搞事业/查真相；扩充对手/伙伴/群像。",
    "单女主": "仅一位女主，1v1 感情线贯穿；其余异性不构成感情竞争。",
    "单男主": "仅一位男主，1v1 感情线贯穿。",
    "1v1": "一对一感情线、双向奔赴，不开后宫。",
    "多女主": "多位女主候选(后宫向)，各有立场/魅力点/独立目标，感情线多线并行。",
    "后宫": "多位女主候选(后宫向)，各有立场与魅力点，勿沦为花瓶。",
    "多男主": "多位男主候选(逆后宫向)，女主为核心视角。",
    "逆后宫": "多位男主候选(逆后宫向)。",
    "双男主": "两位男主 co-lead，戏份均衡、关系张力强(可 CP 可挚友/宿敌)。",
    "双女主": "两位女主 co-lead，戏份均衡、互为镜像或对手。",
    "男女双主": "一男一女双主角，双线交错、戏份均衡，相认后合流。",
    "群像": "弱化单一主角光环，多角色立体群戏，感情线点到为止。",
    "双洁": "(修饰)男女主双方均无情感/身体前史。",
}

INNOVATE = {
    "low": "",
    "medium": "【创新要求】贴合题材爽感的前提下避免套路直给：在 力量机制/世界规则/中心谜团/某一势力 上做出 2~3 个新颖 twist 或跨设定重组，别照抄常见模板。",
    "high": "【创新要求·高】给出一个**高概念**核心创意：颠覆该题材一个习以为常的假设，或引入独特机制/结构，让世界一眼有别于同类；同时保持自洽与可读爽感，不为新而新。",
}

_client = None
_model = None


def chat(sysp, user, temp=0.7):
    return nvlib.chat(_client, _model, sysp, user, temperature=temp)


def parallel(jobs, workers=6):
    """jobs: [(key, user_prompt)]，共用 SYS。返回 {key: 文本}。并发但稳。"""
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut = {ex.submit(chat, SYS, u): k for k, u in jobs}
        for f in as_completed(fut):
            k = fut[f]
            try:
                out[k] = f.result()
            except Exception as e:
                out[k] = f"（生成失败：{e}）"
            print(f"     ✓ {k}")
    return out


def write(base, rel, content):
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if os.path.exists(p):
        print(f"     ⚠ 已存在，跳过：{rel}"); return
    open(p, "w", encoding="utf-8").write((content or "").strip() + "\n")
    print(f"     ✓ 落盘 {rel}")


FORESHADOW_HEAD = ("# 伏笔与回收账本\n\n> 每条伏笔/物件/悬念：埋设章次、内容、预计回收、状态、提醒。\n\n"
                   "| ID | 内容 | 埋设章次 | 预计回收 | 状态 | 备注 |\n|----|------|---------|---------|------|------|\n")
TIMELINE_HEAD = ("# 时间线与季节\n\n> 每章故事内时间/季节、距上章、关键事件，保持时间连续。\n\n"
                 "| 章次 | 故事内时间(相对/季节) | 距上章 | 本章关键事件 | 该事件持续/影响时长 |\n"
                 "|----|----|----|----|----|\n")
EVENTS_HEAD = ("# 事件影响账本\n\n> 重大事件的范围/持续后果/是否收束。\n\n"
               "| 事件 | 发生章次 | 持续时间 | 影响范围 | 仍在生效的后果 | 是否已收束 |\n"
               "|----|----|----|----|----|----|\n")
TEMPLATE = ("---\n章节: 第NNN章\n标题: <标题>\n卷: 第一卷\n出场人物: [角色1, 角色2]\n"
            "场景: <地点>\n字数: 0\n状态: 草稿\n---\n\n# 第NNN章 〔标题〕\n\n<正文从这里开始。>\n")

BIBLE_SCHEMA = ('{"concept":"一句话核心概念","central_conflict":"中心冲突","power_axis":"力量/规则体系一句",'
                '"central_mystery":"贯穿全书的中心谜团","three_acts":{"act1":"","act2":"","act3":""},'
                '"regions":["地理区域名",...],"eras":["历史纪元名",...],'
                '"factions":[{"name":"势力名","stance":"立场/与主角关系","one_line":"一句话定位"}]}')
ROSTER_SCHEMA = ('{"characters":[{"name":"角色名","role":"主角/对手/盟友/灰色/群像",'
                 '"faction":"所属势力","rel":"与主角关系/作用一句"}]}')


def build(args):
    global _client, _model
    d = dict(DEPTH[args.depth])
    sc = max(1.0, float(getattr(args, "scale", 1.0) or 1.0))
    if sc > 1.0:
        for k in ("factions", "chars", "history", "fore", "regions", "eras", "beats"):
            d[k] = max(1, int(round(d[k] * sc)))
    title = args.title or "新书"
    base = args.dir or os.path.join(ROOT, f"新书-{title}")
    gname, gtext = genre.load_preset(args.genre)
    if not gtext:
        print(f"⚠ 题材 {args.genre} 无预设。先 nv genre add {args.genre} 或选：{genre.available()}"); return

    all_tr = tropes.load_genre_tropes(args.genre)
    chosen = [t.strip() for t in (args.tropes or "").split(",") if t.strip()] or list(all_tr.keys())[:3]
    trope_text = "\n\n".join(f"【套路】{t}\n{all_tr.get(t,'')}" for t in chosen if t in all_tr)
    struct_name = {"短篇": "爽文节奏", "中篇": "中篇结构"}.get(args.length, "长篇卷结构")
    struct_text = ""
    for sn in ("黄金三章", struct_name):
        sp = os.path.join(HERE, "structures", f"{sn}.md")
        if os.path.exists(sp):
            struct_text += "\n\n" + open(sp, encoding="utf-8").read()

    # 主角配置 / 视角 / 基调 / 创新度
    cast_bits = [f"主角数量：{args.leads}"]
    if args.gender:
        cast_bits.append(f"主角性别：{args.gender}")
    if args.cp:
        cast_bits.append(f"情感线/CP结构：{args.cp}")
    cp_hint = next((v for k, v in CP_GUIDE.items() if args.cp and k.lower() in args.cp.lower()), "")
    if cp_hint:
        cast_bits.append(f"结构指引：{cp_hint}")
    cast_spec = "；".join(cast_bits)
    pov_line = f"\n【叙事视角】{args.pov}" if args.pov else ""
    tone_line = f"\n【整体基调】{args.tone}" if args.tone else ""
    innov_directive = INNOVATE.get(args.innovate, INNOVATE["medium"])

    cfg = nvlib.load_keys()
    _client, _model = nvlib.client_for(cfg, args.provider or nvlib.conf("models", "writer", "deepseek"))
    print(f"# nv new（{args.depth} 档）生成《{title}》→ {base}")
    print(f"  题材 {gname}｜套路 {chosen}｜势力×{d['factions']} 角色×{d['chars']}｜主角{args.leads}({args.cp or '默认'})｜创新 {args.innovate}｜模型 {_model}\n")

    base_ctx0 = (f"【书名】{title}　【篇幅】{args.length}　【题材】{gname}\n【一句话设定】{args.premise}\n"
                 f"【主角配置】{cast_spec}{pov_line}{tone_line}\n"
                 f"【选用套路】{', '.join(chosen)}\n\n【题材文风预设(语域/禁词/爽点，必须贴合)】\n{gtext}\n\n"
                 f"【套路细则】\n{trope_text}\n\n【结构模板】\n{struct_text}")

    # ---------- Stage0.5 设定创新点（medium/high：旧瓶新酒，不只套路） ----------
    innov_text = ""
    if innov_directive:
        print("◆ Stage0.5 设定创新点…")
        innov_text = chat("你是擅长'旧瓶新酒'的高概念架构师。",
                          base_ctx0 + f"\n\n{innov_directive}\n\n产出【设定创新点】：列 3~5 个让本书在 {gname} 同类里"
                          "脱颖而出的创意(每个：常见套路是什么 → 我们怎么 twist/重组 → 由此带来的新爽点与新冲突)。"
                          "可落地、自洽、贴题材爽感，不要为新而新或脱离类型读者。", temp=0.85)
        print("     ✓ 创新点")
    innov_block = f"\n\n【设定创新点(必须贯穿全书各设定)】\n{innov_text}" if innov_text and not innov_text.startswith("__ERROR__") else ""
    base_ctx = base_ctx0 + innov_block

    # ---------- Stage1 圣经骨架 ----------
    print("◆ Stage1 圣经骨架…")
    raw = chat("你是世界观架构师，只输出 JSON。",
               base_ctx + f"\n\n据此设计世界圣经骨架：势力 {d['factions']} 个、区域 {d['regions']} 个、纪元 {d['eras']} 个。"
               f"势力要立场分明、彼此有张力；区域/纪元要给足以支撑庞大世界。严格输出 JSON：\n{BIBLE_SCHEMA}", temp=0.6)
    bible = nvlib.extract_json(raw, kind="object") or {}
    factions = bible.get("factions", [])[:d["factions"]]
    regions = bible.get("regions", [])
    eras = bible.get("eras", [])
    bible_brief = json.dumps({k: bible.get(k) for k in
                              ("concept", "central_conflict", "power_axis", "central_mystery", "three_acts")},
                             ensure_ascii=False)
    fac_brief = "；".join(f"{f.get('name')}({f.get('stance')})" for f in factions)
    CTX = (base_ctx + f"\n\n【世界圣经·骨架】\n{bible_brief}\n势力：{fac_brief}\n区域：{regions}\n纪元：{eras}")
    print(f"     ✓ 骨架：{len(factions)} 势力 / {len(regions)} 区域 / {len(eras)} 纪元")

    # ---------- Stage2 世界分层（并发） ----------
    print("◆ Stage2 世界分层展开（并发）…")
    jobs = [
        ("力量体系", CTX + "\n\n写【力量/规则体系】：层级、获取与代价、禁忌、与中心谜团的关联。要深、要有独特机制。"),
        ("地理区域", CTX + f"\n\n写【地理与区域】：把 {regions} 各展开为有风土/势力归属/危险的具体地方，并点出关键地点。"),
        ("宗教文化", CTX + "\n\n写【宗教·文化·经济·日常】：信仰体系、阶层、货币与生计、风俗节庆——服务沉浸与冲突。"),
        ("核心谜团", CTX + "\n\n写【核心谜团与禁忌】：贯穿全书的秘密、世界的'真相裂缝'、不可触碰的禁忌，埋下追读引擎。"),
    ]
    if not d["faction_files"]:
        jobs.append(("势力概览", CTX + f"\n\n写【势力/国家/组织】：把 {fac_brief} 各展开(目标/手段/底牌/内部矛盾/与主角关系)。"))
    world_parts = parallel(jobs)

    # 各势力独立档（史诗档：每势力一档，并发）
    fac_files = {}
    if d["faction_files"] and factions:
        print(f"  └ 势力独立档 ×{len(factions)}（并发）…")
        fjobs = [(f["name"], CTX + f"\n\n为势力【{f['name']}】({f.get('one_line','')}, 立场:{f.get('stance','')})"
                  "写一份**深档案**：历史由来、组织架构与关键人物职位、目标与手段、资源与底牌、"
                  "内部派系矛盾、与其它势力的恩怨、与主角的关系走向。") for f in factions]
        fac_files = parallel(fjobs)

    # ---------- Stage3 历史·事件网 ----------
    print("◆ Stage3 历史大事件年表 + 当下在效事件…")
    hist_jobs = [
        ("历史年表", CTX + f"\n\n写【历史大事件年表】：按 {eras} 纪元，列 {d['history']} 个塑造了当下格局的过去大事件"
         "(战争/王朝更替/灾变/封印/背叛/造物等)，每条:时代、事件、后果、给现在留下的钩子。用列表或小标题，要有纵深与因果。"),
        ("当下事件", CTX + "\n\n只输出 markdown 表格【数据行】(不要表头)，3~5 行开篇即在生效的事件，"
         "格式 `| 事件 | ch1 | 持续 | 影响范围 | 仍在生效的后果 | 否 |`。"),
    ]
    hist = parallel(hist_jobs, workers=2)

    # ---------- Stage4 角色群像（扇出） ----------
    print(f"◆ Stage4 角色群像花名册 → 逐人扩写 ×{d['chars']}（并发）…")
    rraw = chat("你是群像架构师，只输出 JSON。",
                CTX + f"\n\n设计 {d['chars']} 人的卡司花名册，跨势力分布。**严格按主角配置安排**：{cast_spec}。"
                f"（{cp_hint or '感情线按题材常规处理'}）——即先确定 {args.leads} 位主角(role 标『主角』，性别按配置)，"
                "再按 CP 结构安排相关角色(多女主→给足女主候选；双男主→两位 co-lead；无cp→不设恋爱对象、扩对手/伙伴/群像)，"
                f"其余补对手阵营/盟友/灰色/群像。**让其中 2~3 人表里不一**(表善实恶或表恶实善)、多数角色亦正亦邪有灰度，"
                f"别非好即坏。每人简短一行(rel 里点出其'真实面'若与表面不同)。严格输出 JSON：\n{ROSTER_SCHEMA}", temp=0.6)
    roster = (nvlib.extract_json(rraw, kind="object") or {}).get("characters", [])[:d["chars"]]
    if not roster:
        roster = [{"name": "主角", "role": "主角", "faction": "", "rel": "本书主角"}]
    roster_brief = "\n".join(f"- {c.get('name')}［{c.get('role')}/{c.get('faction')}］{c.get('rel')}" for c in roster)

    def card_prompt(c):
        lead = "主角" in c.get("role", "")
        return (CTX + f"\n\n【花名册】\n{roster_brief}\n\n为角色【{c.get('name')}】"
                f"({c.get('role')}/{c.get('faction')}/{c.get('rel')}) 写**有深度、多角度**的人物卡，**字段名与内容同一行**："
                f"\n`## {c.get('name')}（{c.get('role')}）`\n`- 外貌：{'详写一段，给标志特征' if lead else '一两句抓辨识度'}`"
                "\n`- 声口：<说话特征>`\n`- 公开人设：<世人/外人眼中的他>`"
                "\n`- 真实内核：<他实际是什么样、真正在意什么(作者层，可与公开人设错位)>`"
                "\n`- 善恶错位：<表善实恶/表恶实善/亦正亦邪(灰)/名实相符 —— 择一并点明>`"
                "\n`- 自我逻辑：<从他自己角度，他为何觉得自己没错(他的正义/苦衷/执念)>`"
                "\n`- 隐藏目标：<不为人知的真实图谋，可与下面的公开目标不同>`"
                "\n`- 底线：<他绝不会做的事/逆鳞>`\n`- 行为逻辑：<底层准则一句>`\n`- 当前目标：<此刻公开追求一句>`"
                "\n`- 背景：<来历与处境>`\n"
                "要求：**不脸谱化**——反派也要有他自己信服的理由、好人也要有阴影/代价；与世界圣经/势力/创新点自洽。贴题材语域。")
    cards = parallel([(c.get("name", f"角色{i}"), card_prompt(c)) for i, c in enumerate(roster)], workers=8)
    chars_md = "# 设定/人物.md\n\n> 角色群像（nv new 生成·Draft，请精修）。\n\n" + \
               "\n\n".join(cards.get(c.get("name", f"角色{i}"), "") for i, c in enumerate(roster))

    rel_md = ""
    if d["matrix"]:
        rel_md = chat(SYS, f"【花名册】\n{roster_brief}\n\n据此写【人物关系.md】：主要角色间的关系(亲情/师徒/敌对/同盟/爱情/利用)"
                      "与张力，跨势力恩怨，以及随剧情可能的演进。可用关系矩阵或分组列述。")

    # ---------- Stage5 大纲 ----------
    print("◆ Stage5 总纲 + 分卷事件链…")
    out_jobs = [
        ("总纲", CTX + f"\n\n【花名册】\n{roster_brief}\n\n写【大纲/总纲.md】：一句话主题、核心冲突、主角想要什么、赌注、"
         "三幕结构(各阶段要点)、至少 5 条贯穿主线的长线(给名字，关联势力/谜团)。"),
        ("分卷", CTX + f"\n\n【花名册】\n{roster_brief}\n\n写【大纲/分卷大纲.md】：按结构分卷({'多卷' if args.length=='长篇' else '分幕'})，"
         f"每卷给 {d['beats']} 个情节点(目标/冲突/卷高潮/该埋该收的伏笔)，卷与卷形成升级与事件链。"
         "**铁律：人物一律用上面花名册里的名字，绝不新造主要角色名；与总纲、人物.md 完全一致。**"),
        ("文风", CTX + f"\n\n写【设定/文风.md】：以《{title}》为对象，把题材预设落成本书专属文风细则"
         f"(视角人称{('=' + args.pov) if args.pov else ''}/语气基调{('=' + args.tone) if args.tone else ''}/句子节奏/对话/"
         "语域禁忌表/反AI味铁律/外貌硬约束)。视角与基调要与主角配置自洽(双线→交错限知，群像→多视角)。"),
    ]
    o = parallel(out_jobs, workers=3)

    # ---------- Stage6 伏笔网 ----------
    print("◆ Stage6 伏笔网…")
    fore = chat(SYS, CTX + f"\n\n【花名册】\n{roster_brief}\n\n只输出 markdown 表格【数据行】(不要表头)："
                f"设计 {d['fore']} 条互相勾连的伏笔(挂到势力/角色/历史/谜团)，每行 "
                "`| F001 | 内容 | ch1 | 主线后期 | 进行中 | 关联 |`，ID 从 F001 连号。")
    fore_rows = "\n".join(l for l in (fore or "").splitlines() if l.strip().startswith("|") and "F0" in l)

    # ---------- Stage6.5 世界百科·扇出（saga 冰山档：水下设定大到正文用不完） ----------
    aspects_out, era_out, reg_out = {}, {}, {}
    if d.get("aspects"):
        print(f"◆ Stage6.5 世界百科扇出（{len(WORLD_ASPECTS)} 类 + {len(eras)} 纪元 + {len(regions)} 区域，并发）…")
        ajobs = [(a, CTX + f"\n\n写【{a}】：尽可能详尽、具体、条目化、自洽，给出可被剧情随时取用的丰富细节。"
                  "这是冰山水下部分——**宁多勿略**，正文用不到也要写厚。") for a in WORLD_ASPECTS]
        aspects_out = parallel(ajobs, workers=8)
        if eras:
            era_out = parallel([(e, CTX + f"\n\n为纪元【{e}】写**详尽编年史**：起止、关键事件序列、代表人物、"
                                 "对当下格局的因果影响。") for e in eras], workers=6)
        if regions:
            reg_out = parallel([(r, CTX + f"\n\n为区域【{r}】写**方志**：地貌/气候/城镇与势力归属/危险/物产/"
                                 "代表人物/可发生的剧情/与主线关联。") for r in regions], workers=6)

    # ---------- Stage7 组装落盘 ----------
    print("◆ Stage7 落盘…")
    world_md = (f"# 设定/世界观.md ——《{title}》（{gname}）\n\n"
                f"> nv new（{args.depth}档）生成·Draft，请精修。\n\n"
                f"## 核心概念与冲突\n- 概念：{bible.get('concept','')}\n- 中心冲突：{bible.get('central_conflict','')}\n"
                f"- 力量轴：{bible.get('power_axis','')}\n- 中心谜团：{bible.get('central_mystery','')}\n\n"
                f"## 力量/规则体系\n{world_parts.get('力量体系','')}\n\n"
                f"## 地理与区域\n{world_parts.get('地理区域','')}\n\n"
                f"## 势力概览\n{world_parts.get('势力概览','') or '（见 设定/势力/ 各独立档）'}\n\n"
                f"## 宗教·文化·经济\n{world_parts.get('宗教文化','')}\n\n"
                f"## 历史大事件年表\n{hist.get('历史年表','')}\n\n"
                f"## 核心谜团与禁忌\n{world_parts.get('核心谜团','')}\n")
    write(base, "设定/世界观.md", world_md)
    if innov_text and not innov_text.startswith("__ERROR__"):
        write(base, "设定/设定创新.md", f"# 设定创新点 ——《{title}》（{args.innovate} 档）\n\n"
              "> 让本书有别于同类的高概念/twist；写作与审计应据此守住'不落俗套'。\n\n" + innov_text)
    for fname, ftext in fac_files.items():
        write(base, f"设定/势力/{nvlib_safe(fname)}.md", f"# 势力·{fname}\n\n{ftext}")
    # saga 冰山档：世界百科 / 分纪元编年 / 分区方志 各成独立深档（水下设定，正文用不完）
    for aname, atext in aspects_out.items():
        write(base, f"设定/世界设定/{nvlib_safe(aname)}.md", f"# {aname}\n\n{atext}")
    if era_out:
        write(base, "设定/世界设定/历史编年.md",
              "# 历史编年（分纪元详述）\n\n" + "\n\n".join(f"## {k}\n{v}" for k, v in era_out.items()))
    if reg_out:
        write(base, "设定/世界设定/地理图志.md",
              "# 地理图志（分区方志）\n\n" + "\n\n".join(f"## {k}\n{v}" for k, v in reg_out.items()))
    write(base, "设定/人物.md", chars_md)
    if rel_md:
        write(base, "设定/人物关系.md", rel_md)
    write(base, "大纲/总纲.md", o.get("总纲", ""))
    write(base, "大纲/分卷大纲.md", o.get("分卷", ""))
    write(base, "设定/文风.md", o.get("文风", ""))
    write(base, "追踪/伏笔与回收.md", FORESHADOW_HEAD + (fore_rows + "\n" if fore_rows else ""))
    ev_rows = "\n".join(l for l in (hist.get("当下事件", "")).splitlines() if l.strip().startswith("|"))
    write(base, "追踪/事件影响.md", EVENTS_HEAD + (ev_rows + "\n" if ev_rows else ""))
    write(base, "追踪/时间线与季节.md", TIMELINE_HEAD)
    write(base, "追踪/实体状态.md", "# 实体状态账本·索引\n\n> 真相源在 实体/<名>.md；改完 nv ledger reindex。\n")
    write(base, "追踪/交互记录.md", "# 交互记录账本（角色历次交互简记·防走形）\n\n"
          "> 重逢前 `nv interact log A B` 回顾，避免人物关系走形；写后 nv archive 抽 interactions、apply --accept interaction 累积。\n\n"
          "| 章次 | 角色A | 角色B | 互动概要 | 影响/遗留 |\n|----|------|------|---------|----------|\n")
    os.makedirs(os.path.join(base, "追踪", "实体"), exist_ok=True)
    write(base, "模板/章节模板.md", TEMPLATE)
    os.makedirs(os.path.join(base, "章节"), exist_ok=True)
    os.makedirs(os.path.join(base, "章节工作区"), exist_ok=True)
    write(base, "进度.md",
          f"# 写作进度 ——《{title}》（{gname}）\n\n## 当前状态\n- 题材：{gname}　套路：{', '.join(chosen)}\n"
          f"- 一句话设定：{args.premise}\n- 规模：势力×{len(factions)} 角色×{len(roster)} 史事年表×{d['history']}\n"
          f"- 阶段：开书工程已生成（{args.depth}档），待精修后动笔\n\n## 待办\n- [ ] 通读精修 设定/大纲\n"
          f"- [ ] nv use {base}；nv kg build --source 设定/\n- [ ] 写黄金三章\n")
    nvdir = os.path.join(base, ".nv"); os.makedirs(nvdir, exist_ok=True)
    open(os.path.join(nvdir, "genre.txt"), "w", encoding="utf-8").write(gname + "\n")

    print(f"\n✅ 开书工程已生成（{args.depth}档{('·scale '+str(sc)) if sc>1 else ''}）→ {base}")
    print(f"   规模：势力 {len(factions)}（{'独立档' if d['faction_files'] else '概览'}）｜角色 {len(roster)}｜历史事件 {d['history']}｜伏笔 {d['fore']}")
    if d.get("aspects"):
        print(f"   冰山·世界百科：{len(aspects_out)} 类 + 分纪元编年({len(era_out)}) + 分区方志({len(reg_out)}) → 设定/世界设定/")
        print("   （水下设定远多于正文所需；写作时 nv start/context 只注入相关切片，不撑爆每章 prompt）")
    print("   下一步：")
    print(f"   ① nv use {base}      （切到这本书）")
    print("   ② 通读精修 设定/ 大纲/（Draft）；想再加深某块：nv expand 势力|历史|群像 --n N")
    print("   ③ nv kg build --source 设定/  →  nv start <角色> --at 1")
    print("  ⚠ LLM 起草的 Draft，人名/设定/逻辑请通读核对再开写。")


def nvlib_safe(name):
    import re
    return re.sub(r'[\\/:*?"<>|]', "_", str(name)).strip() or "未命名"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--genre", required=True)
    ap.add_argument("--premise", required=True, help="一句话设定")
    ap.add_argument("--title", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--tropes", default="", help="逗号分隔，缺省取该题材前3条")
    # 主角配置 / 视角 / 基调 / 创新度
    ap.add_argument("--leads", type=int, default=1, help="主角数量")
    ap.add_argument("--gender", default="", help="主角性别(男/女/…)，缺省让模型按题材推断")
    ap.add_argument("--cp", default="", help="情感线/CP结构：无cp/单女主/1v1/多女主(后宫)/多男主/双男主/双女主/男女双主/群像/双洁…")
    ap.add_argument("--pov", default="", help="叙事视角(第三人称限知/第一人称/多线交错…)")
    ap.add_argument("--tone", default="", help="整体基调(热血/治愈/暗黑/爽/沉郁/幽默/史诗…)")
    ap.add_argument("--innovate", default="medium", choices=["low", "medium", "high"],
                    help="设定创新度：low=稳走套路 / medium=2~3处twist(默认) / high=高概念颠覆")
    ap.add_argument("--length", default="长篇", choices=["长篇", "中篇", "短篇"],
                    help="中篇=单弧分幕(~20-60场)，配 --depth deep/standard 更合身")
    ap.add_argument("--depth", default="epic", choices=["standard", "deep", "epic", "saga"],
                    help="saga=冰山档(势力16/角色60/史事50+世界百科扇出，最庞大·慢·贵)")
    ap.add_argument("--scale", type=float, default=1.0, help="数量倍率(配 saga 再加码，如 --scale 1.5)")
    ap.add_argument("--dir", default="", help="目标目录，缺省 <project>/新书-<书名>")
    ap.add_argument("--provider", default="", choices=["", "openai", "deepseek"])
    build(ap.parse_args())


if __name__ == "__main__":
    main()

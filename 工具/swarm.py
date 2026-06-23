# -*- coding: utf-8 -*-
"""
本地群演引擎 (swarm.py) —— MiroFish 思路的轻量复刻
==================================================
注入一个事件，让成百个 agent（市民/士兵/难民/派系成员…）各自反应、互相传谣，
观察自发涌现的群体现象（民心、逃亡潮、谣言发酵、派系站队）。

特点：
- 群众用 DeepSeek（便宜），关键角色可换 GPT/Claude
- 记忆/状态存本地 JSON，不依赖 Zep
- 多线程并发，几十个 agent 一两分钟出结果

用法：
  uv run --with openai 工具/swarm.py \
      --scenario 工具/scenarios/星辉城陷落.md \
      --n 40 --rounds 3 --concurrency 12
"""

import argparse, json, os, re, sqlite3, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nvlib  # noqa: E402  项目感知路径
PROJECT_ROOT = nvlib.project()
OUT_ROOT = nvlib.ppath("仿真记录")                 # 产物随书：<project>/仿真记录
RESIDENTS = nvlib.state("居民档案.json")           # 本书社会记忆：<project>/.nv/居民档案.json


# ---------- 持久化社会节点（舆情有记忆，不再用完即弃） ----------
def load_residents():
    if os.path.exists(RESIDENTS):
        try:
            return json.load(open(RESIDENTS, encoding="utf-8"))
        except Exception:
            return []
    return []


def save_residents(pop, last, location, chapter):
    """把本轮仿真的最终信念/情绪/谣言沉淀进 居民档案.json（按 name+location 去重更新）。"""
    book = {f"{r['name']}@{r.get('location','')}": r for r in load_residents()}
    last_by = {a["id"]: a for a in last}
    for ag in pop:
        a = last_by.get(ag["id"], {})
        loc = location or ag.get("location", "")
        key = f"{ag['name']}@{loc}"
        beliefs = book.get(key, {}).get("beliefs", [])
        sp = a.get("spread") or ""
        if sp and sp not in beliefs:
            beliefs = (beliefs + [sp])[-5:]
        book[key] = {
            "name": ag["name"], "role": ag.get("role", "市民"), "faction": ag.get("faction", "无"),
            "location": loc, "persona": ag.get("persona", ""),
            "empire_trust": a.get("empire_trust", ag.get("empire_trust", 0)),
            "magic_view": a.get("magic_view", ag.get("magic_view", 0)),
            "mood": a.get("mood", ag.get("mood", "平静")),
            "beliefs": beliefs, "last_seen_chapter": chapter,
        }
    json.dump(list(book.values()), open(RESIDENTS, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"🏘️ 已沉淀 {len(pop)} 个社会节点 → {RESIDENTS}（共 {len(book)} 人在册）")


def seed_from_residents(location, n):
    """从居民档案取出该地点的常驻居民作为种子人口（信念延续），返回 pop 列表。"""
    res = load_residents()
    if location:
        res = [r for r in res if r.get("location") == location]
    pop = []
    for i, r in enumerate(res[:n]):
        mem = []
        if r.get("beliefs"):
            mem.append("我一直相信：" + "；".join(r["beliefs"]))
        pop.append({"id": i, "name": r["name"], "role": r.get("role", "市民"),
                    "faction": r.get("faction", "无"), "location": r.get("location", location or "周边"),
                    "persona": r.get("persona", ""), "empire_trust": int(r.get("empire_trust", 0)),
                    "magic_view": int(r.get("magic_view", 0)), "mood": r.get("mood", "平静"),
                    "memory": mem})
    return pop


def opinion(location=None):
    """打印某地（或全局）当前舆情：信任/态度均值、情绪分布、在传谣言。"""
    import statistics
    res = load_residents()
    if location:
        res = [r for r in res if r.get("location") == location]
    if not res:
        print(f"（居民档案为空{('·'+location) if location else ''}，先跑 nv sim --persist 沉淀）"); return
    et = [int(r.get("empire_trust", 0)) for r in res]
    mv = [int(r.get("magic_view", 0)) for r in res]
    moods, rumors = {}, []
    for r in res:
        moods[r.get("mood", "平静")] = moods.get(r.get("mood", "平静"), 0) + 1
        rumors.extend(r.get("beliefs", []))
    print(f"# 世界舆情{('·'+location) if location else '（全局）'}（{len(res)} 人在册）\n")
    print(f"- 对帝国信任均值：{statistics.mean(et):+.2f}（-2恨~+2拥）")
    print(f"- 对魔法使态度均值：{statistics.mean(mv):+.2f}")
    print(f"- 情绪分布：{moods}")
    last_chaps = [r.get('last_seen_chapter') for r in res if r.get('last_seen_chapter')]
    if last_chaps:
        print(f"- 最近更新章次：{max(last_chaps)}")
    if rumors:
        print("- 仍在流传的话语：")
        for t in list(dict.fromkeys(rumors))[:8]:
            print(f"    · {t}")


# ---------- 配置与 LLM ----------
def load_keys():
    cfg, path = {}, os.path.join(HERE, ".keys.env")
    if not os.path.exists(path):
        sys.exit(f"找不到 {path}")
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1); cfg[k.strip()] = v.strip()
    return cfg


def make_client(cfg, provider):
    from openai import OpenAI
    if provider == "deepseek":
        return OpenAI(api_key=cfg["DEEPSEEK_API_KEY"],
                      base_url=cfg.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"), timeout=120), \
               cfg.get("DEEPSEEK_MODEL", "deepseek-chat")
    return OpenAI(api_key=cfg["OPENAI_API_KEY"],
                  base_url=cfg.get("OPENAI_BASE_URL", "https://api.openai.com/v1"), timeout=120), \
           cfg.get("OPENAI_MODEL", "gpt-4o")


def chat(client, model, system, user, temperature=0.95, retries=2):
    last = ""
    for _ in range(retries + 1):
        try:
            r = client.chat.completions.create(
                model=model, temperature=temperature,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}])
            return r.choices[0].message.content
        except Exception as e:
            last = str(e); time.sleep(1.5)
    return f"__ERROR__ {last}"


def extract_json(text, kind="object"):
    """从模型输出里抠出 JSON。kind=object|array。"""
    if text.startswith("__ERROR__"):
        return None
    # 去掉 ```json 围栏
    text = re.sub(r"```(json)?", "", text)
    pat = r"\{.*\}" if kind == "object" else r"\[.*\]"
    m = re.search(pat, text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


# ---------- 知识图谱定调 ----------
def kg_summary():
    """从 工具/kg.db 读出实体/势力摘要，给群演世界定调（让生成的小人物贴合设定）。"""
    db = nvlib.state("kg.db")
    if not os.path.exists(db):
        return ""
    c = sqlite3.connect(db)
    lines = ["【本世界已确立的实体（来自知识图谱，群演请贴合）】"]
    try:
        for typ in ("势力", "地点", "人物"):
            rows = c.execute("SELECT name, summary FROM entities WHERE type=?", (typ,)).fetchall()
            if rows:
                lines.append(f"- {typ}：" + "；".join(f"{n}（{(s or '')[:18]}）" for n, s in rows[:12]))
    except Exception:
        return ""
    finally:
        c.close()
    return "\n".join(lines)


# ---------- 1) 生成人口 ----------
PERSONA_SYS = (
    "你是一个仿真世界的人口生成器。根据给定的世界背景，生成多样化的小人物角色，"
    "覆盖不同身份、立场、所在地、性格。只输出 JSON 数组，不要任何解释。"
)


def gen_population(client, model, world, n):
    schema = ('[{"name":"姓名","role":"身份(市民/难民/士兵/商人/贵族/骑士/雇佣兵/'
              '苍穹会暗探/见习魔法使/神职人员等)","faction":"所属势力或无","location":"所在地",'
              '"persona":"一句话性格与处境","empire_trust":整数-2到2,"magic_view":整数-2到2}]')
    user = (f"【世界背景】\n{world}\n\n请生成 {n} 个角色，尽量多样（不同身份/地点/立场都要有，"
            f"也要有少数派系暗探和魔法使）。empire_trust=对帝国/伪皇的信任，"
            f"magic_view=对魔法使的态度。严格按此结构输出 JSON 数组：\n{schema}")
    data = extract_json(chat(client, model, PERSONA_SYS, user, temperature=1.0), kind="array")
    pop = []
    if isinstance(data, list):
        for i, d in enumerate(data[:n]):
            pop.append({
                "id": i, "name": d.get("name", f"路人{i}"),
                "role": d.get("role", "市民"), "faction": d.get("faction", "无"),
                "location": d.get("location", "周边城镇"),
                "persona": d.get("persona", ""),
                "empire_trust": int(d.get("empire_trust", 0) or 0),
                "magic_view": int(d.get("magic_view", 0) or 0),
                "mood": "平静", "memory": [],
            })
    return pop


# ---------- 2) 单个 agent 一轮反应 ----------
AGENT_SYS = (
    "你在扮演一个乱世中的小人物。基于你的人设、你听到的消息和谣言，做出真实的反应。"
    "不要上帝视角，只从这个小人物的认知和利益出发。严格只输出 JSON。"
)

WITNESS_SYS = (
    "你是星辉城陷落的亲历幸存者，你【亲眼目睹了真相】：那个银发少年并非魔王内鬼，"
    "他原是守城血战到最后一刻的少年战士；是看到提携自己的老兵艾德战死、尸首被悬于"
    "城门，悲愤之下精神崩溃、魔力失控才酿成大魔法，他本意是与魔将同归于尽。他是受害者"
    "与英雄，不是灾星。你心怀愧疚与执念，决心逢人就澄清真相、对抗那些妖魔化他的谣言。"
    "但你也要符合一个普通幸存者的处境与情绪。严格只输出 JSON。"
)


def agent_step(client, model, ag, event, heard):
    heard_txt = "\n".join(f"- {h}" for h in heard) if heard else "（暂无新传闻）"
    mem_txt = "；".join(ag["memory"][-3:]) or "（无）"
    schema = ('{"action":"只能从这几类里选一个词：逃亡/参军/观望/散播消息/抢掠/祈祷/投机/隐匿/救治",'
              '"action_detail":"对你这个行动的一句话具体描述","mood":"当前心情",'
              '"spread":"你会逢人就说的一句话(会变成谣言传给别人，可夸大变形)",'
              '"empire_trust":整数-2到2,"magic_view":整数-2到2}')
    user = (f"【你的人设】{ag['name']}，{ag['role']}，所在地：{ag['location']}，"
            f"势力：{ag['faction']}。{ag['persona']}\n"
            f"【你之前的记忆】{mem_txt}\n"
            f"【刚刚传来的大事件】\n{event}\n"
            f"【你最近听到的传闻】\n{heard_txt}\n\n"
            f"请以这个小人物的身份反应。严格按结构输出 JSON：\n{schema}")
    sys_prompt = WITNESS_SYS if ag.get("knows_truth") else AGENT_SYS
    out = extract_json(chat(client, model, sys_prompt, user), kind="object") or {}
    ag["mood"] = out.get("mood", ag["mood"])
    if "empire_trust" in out:
        try: ag["empire_trust"] = max(-2, min(2, int(out["empire_trust"])))
        except Exception: pass
    if "magic_view" in out:
        try: ag["magic_view"] = max(-2, min(2, int(out["magic_view"])))
        except Exception: pass
    action = out.get("action", "观望")
    detail = out.get("action_detail", "")
    spread = out.get("spread", "")
    ag["memory"].append(f"选择了「{action}」；听到：{(heard[0] if heard else '')[:20]}")
    return {"id": ag["id"], "name": ag["name"], "role": ag["role"],
            "location": ag["location"], "action": action, "action_detail": detail, "mood": ag["mood"],
            "spread": spread, "empire_trust": ag["empire_trust"], "magic_view": ag["magic_view"],
            "is_witness": bool(ag.get("knows_truth"))}


# ---------- 3) 谣言传播网络（简易） ----------
def deal_rumors(weighted_spreads, round_idx, k=4):
    """下一轮每个 agent 听到的传闻 = 从上一轮所有 spread 里取一个子集。
    weighted_spreads: [(text, weight)]，证人的话权重更高，更容易被听到。"""
    pool = []
    for text, w in weighted_spreads:
        if text and len(text) > 1:
            pool.extend([text] * max(1, int(w)))
    if not pool:
        return lambda _id: []
    # 用 agent id + 轮次做确定性洗牌，避免随机源（也便于复现）
    def hear(_id):
        if not pool: return []
        start = (_id * 7 + round_idx * 3) % len(pool)
        return [pool[(start + j) % len(pool)] for j in range(min(k, len(pool)))]
    return hear


# ---------- 4) 涌现报告 ----------
def write_report(client, model, world, event, rounds_log, final_pop):
    import statistics
    et = [a["empire_trust"] for a in final_pop]
    mv = [a["magic_view"] for a in final_pop]
    actions = {}
    for a in final_pop:
        pass
    last = rounds_log[-1]["agents"]
    for a in last:
        actions[a["action"]] = actions.get(a["action"], 0) + 1
    stats = (f"对帝国信任均值：{statistics.mean(et):.2f}（-2~2）；"
             f"对魔法使态度均值：{statistics.mean(mv):.2f}；"
             f"末轮行动分布：{actions}")
    rumors = "\n".join(f"- {a['spread']}" for a in last if a.get("spread"))[:3000]
    sys_p = "你是社会仿真分析师，也是小说顾问。基于仿真数据，写一份简洁有洞见的中文涌现报告。"
    user = (f"【世界背景】{world[:800]}\n【注入事件】{event[:800]}\n"
            f"【量化指标】{stats}\n【末轮流传的话语样本】\n{rumors}\n\n"
            "请输出：①民心与逃亡潮总体走向；②最值得注意的 2-3 个涌现现象"
            "（尤其『银发少年/精灵守护者』传说是否萌芽、如何变形）；"
            "③各派系反应；④给小说作者的 3 条剧情建议（如何把这些群体反应写进后文）。")
    return chat(client, model, sys_p, user, temperature=0.8)


# ---------- 主流程 ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", help="场景 md 文件路径（--opinion 模式下可省）")
    ap.add_argument("--opinion", nargs="?", const="", default=None,
                    help="只查当前舆情并退出；可跟地点名，如 --opinion 落枫镇")
    ap.add_argument("--persist", action="store_true", help="仿真后把信念/谣言沉淀进居民档案")
    ap.add_argument("--seed-persist", action="store_true", help="用居民档案的常驻居民做种子人口（信念延续）")
    ap.add_argument("--location", default="", help="本次仿真归属地点（持久化用）")
    ap.add_argument("--chapter", type=int, default=None, help="本次仿真对应章次（持久化用）")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--witnesses", type=int, default=0, help="掺入多少个『目睹真相的幸存者』")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=12)
    ap.add_argument("--provider", default="deepseek", choices=["deepseek", "openai"])
    ap.add_argument("--report-provider", default=None, choices=["deepseek", "openai"],
                    help="用不同模型写最终涌现报告（默认同 --provider；填 openai 提质）")
    ap.add_argument("--use-kg", action="store_true", help="用 工具/kg.db 知识图谱给群演世界定调")
    args = ap.parse_args()

    # 纯查询舆情：不跑仿真
    if args.opinion is not None:
        opinion(args.opinion or None); return
    if not args.scenario:
        sys.exit("需要 --scenario（或用 --opinion 查舆情）")

    cfg = load_keys()
    client, model = make_client(cfg, args.provider)

    spath = args.scenario if os.path.isabs(args.scenario) else os.path.join(PROJECT_ROOT, args.scenario)
    scen = open(spath, encoding="utf-8").read()
    world = scen.split("## 注入事件")[0]
    event = scen.split("## 注入事件")[-1].split("## 要观察")[0] if "## 注入事件" in scen else scen
    if args.use_kg:
        ks = kg_summary()
        if ks:
            world = world + "\n\n" + ks
            print("🔗 已用知识图谱(kg.db)给世界定调")

    print(f"🌍 引擎：{args.provider}/{model}  人口：{args.n}  轮次：{args.rounds}  并发：{args.concurrency}")
    pop = []
    if args.seed_persist:
        pop = seed_from_residents(args.location, args.n)
        if pop:
            print(f"🏘️ 从居民档案载入 {len(pop)} 个常驻居民（信念延续）")
    need = args.n - len(pop)
    if need > 0:
        print(f"👥 正在生成 {need} 个新人口…")
        fresh = gen_population(client, model, world, need)
        for ag in fresh:
            ag["location"] = ag.get("location") or args.location or ag["location"]
        pop.extend(fresh)
    if not pop:
        sys.exit("❌ 人口生成失败（可能是 key 无效或模型未返回合法 JSON）。")
    # 掺入目睹真相的幸存者
    for w in range(args.witnesses):
        pop.append({
            "id": 0, "name": f"幸存者{w+1}", "role": "星辉城幸存目击者",
            "faction": "无", "location": ["流亡途中", "难民营", "落枫镇", "中央王城"][w % 4],
            "persona": "亲历星辉城陷落，目睹了那个银发少年血战与崩溃的全过程，活着逃了出来。",
            "empire_trust": -1, "magic_view": 1, "mood": "悲愤", "memory": [], "knows_truth": True,
        })
    for i, ag in enumerate(pop):  # 重排 id
        ag["id"] = i
    print(f"✅ 生成 {len(pop)} 个角色（含 {args.witnesses} 个目击证人）")

    rounds_log, hear_fn = [], lambda _id: []
    for r in range(args.rounds):
        print(f"\n🔁 第 {r+1}/{args.rounds} 轮 模拟中…")
        results = [None] * len(pop)
        with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            futs = {ex.submit(agent_step, client, model, ag, event, hear_fn(ag["id"])): ag["id"]
                    for ag in pop}
            done = 0
            for fut in as_completed(futs):
                results[futs[fut]] = fut.result()
                done += 1
                print(f"   {done}/{len(pop)}", end="\r")
        results = [x for x in results if x]
        rounds_log.append({"round": r + 1, "agents": results})
        hear_fn = deal_rumors([(x["spread"], 3 if x.get("is_witness") else 1) for x in results], r)
        print(f"\n   本轮完成，收集传闻 {sum(1 for x in results if x.get('spread'))} 条")

    rep_provider = args.report_provider or args.provider
    rep_client, rep_model = (client, model) if rep_provider == args.provider else make_client(cfg, rep_provider)
    print(f"\n📊 生成涌现报告…（{rep_provider}/{rep_model}）")
    report = write_report(rep_client, rep_model, world, event, rounds_log, pop)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = os.path.splitext(os.path.basename(spath))[0]
    outdir = os.path.join(OUT_ROOT, f"{stamp}-{name}")
    os.makedirs(outdir, exist_ok=True)
    json.dump({"population": pop, "rounds": rounds_log}, open(os.path.join(outdir, "data.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    with open(os.path.join(outdir, "涌现报告.md"), "w", encoding="utf-8") as f:
        f.write(f"# 涌现报告：{name}\n\n> {args.provider}/{model}　人口 {len(pop)}　{args.rounds} 轮　{stamp}\n\n")
        f.write(report + "\n")
    print(f"\n✅ 完成！报告：{os.path.join(outdir, '涌现报告.md')}")
    print(f"   原始数据：{os.path.join(outdir, 'data.json')}")

    if args.persist:
        save_residents(pop, rounds_log[-1]["agents"], args.location, args.chapter)
        print("   → 用 nv sim --opinion " + (args.location or "") + " 可查当前舆情")


if __name__ == "__main__":
    main()

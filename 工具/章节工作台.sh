#!/usr/bin/env bash
# 章节工作台 —— 开新对话写某章时，第一件事就跑它。
# 给出场角色(+可选 --at 章次)，一次性打印：
#   ① kg 静态关系(防剧透)  ② 动态状态切片(账本：当前态/忘却/时间线/在效事件/到期伏笔)
#   ③ 大纲相关条目  ④ 最近进度
# 让一个全新会话立刻知道"现在该写什么、谁是谁、上次写到哪、谁知道什么"。
# 用法： bash 工具/章节工作台.sh 莱 艾德 --at 81
set -uo pipefail
export PATH="/c/Users/ZestYi/.local/bin:$PATH"
export PYTHONUTF8=1
TOOL_HOME="H:/小说/工具"                       # 工具家目录（共用）
PROJECT="${NV_PROJECT:-H:/小说}"               # 当前书数据根
export NV_PROJECT="$PROJECT"
cd "$PROJECT"                                   # 大纲/进度.md 等相对 grep 作用于本书

# 解析 --at N / --location 地（其余位置参数都当角色名）
AT=""
LOC=""
NAMES=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --at) AT="$2"; shift 2 ;;
    --location) LOC="$2"; shift 2 ;;
    *) NAMES+=("$1"); shift ;;
  esac
done

if [ "${#NAMES[@]}" -eq 0 ]; then
  echo "用法：bash 工具/章节工作台.sh <出场角色...> [--at 章次]   例：bash 工具/章节工作台.sh 莱 艾德 --at 81"
  exit 1
fi

echo "==================== ① 静态关系（kg·防剧透） ===================="
AT_ARG=()
[ -n "$AT" ] && AT_ARG=(--at "$AT")
uv run --with openai "$TOOL_HOME/kg.py" inject --characters "${NAMES[@]}" --between "${AT_ARG[@]}" 2>&1 \
  || echo "(知识图谱未就绪，先跑 nv kg build)"

echo ""
echo "==================== ①.5 角色互动指引（按关系等级×情况） ===================="
uv run "$TOOL_HOME/interact.py" pairs "${NAMES[@]}" "${AT_ARG[@]}" 2>&1 \
  || echo "(互动指引读取失败)"
echo "  写对手戏要某对的详卡/范例对话：nv interact card <A> <B> --at $AT --scene 私下|公开|危机|第三者 [--llm]"

echo ""
echo "==================== ①.6 人物内核（作者层·表里层次） + 历史交互（重逢回顾·防走形） ===================="
uv run "$TOOL_HOME/interact.py" brief "${NAMES[@]}" "${AT_ARG[@]}" 2>&1 \
  || echo "(内核/历史交互读取失败；可单看 nv interact log A B)"

echo ""
echo "==================== ② 动态状态切片（账本） ===================="
uv run "$TOOL_HOME/ledger.py" inject --characters "${NAMES[@]}" "${AT_ARG[@]}" 2>&1 \
  || echo "(动态账本读取失败，检查 追踪/)"

echo ""
echo "==================== ③ 大纲相关条目 ===================="
if [ -f "大纲/总纲.md" ]; then
  echo "— 总纲主题/核心冲突 —"
  grep -A1 -E "一句话主题|核心冲突|主角想要|赌注" 大纲/总纲.md 2>/dev/null | grep -v "^--" | head -20
fi
echo "— 提到出场角色的大纲行 —"
for name in "${NAMES[@]}"; do
  grep -rn "$name" 大纲/ 2>/dev/null | head -6
done

if [ -n "$LOC" ]; then
  echo ""
  echo "==================== ④ 当地社会记忆（群演沉淀·$LOC） ===================="
  uv run --with openai "$TOOL_HOME/swarm.py" --opinion "$LOC" 2>&1 \
    || echo "(无$LOC 舆情，先跑 nv sim --persist --location $LOC)"
fi

echo ""
echo "==================== ⑤ 最近进度 ===================="
if [ -f "进度.md" ]; then
  grep -E "已完成章节|当前字数|阶段" 进度.md 2>/dev/null | head -5
  echo "— 章节台账末尾 —"
  tail -8 进度.md 2>/dev/null
fi

echo ""
echo "==================== ⑥ 节奏与钩子（详略有度·钩子节拍） ===================="
if [ -n "$AT" ]; then
  uv run "$TOOL_HOME/pace.py" card "$AT" 2>&1 || echo "(节奏卡读取失败)"
else
  echo "（给 --at <章次> 才能出本章节奏卡：本章戏份/目标字数/详略指引/大钩子节拍）"
  echo "  口诀：重场精写、日常轻写——别均匀；每章留小钩子；每 10-20 章一个大钩子。"
fi

echo ""
echo "==================== ⑦ 当前题材文风 ===================="
GENRE=$(uv run "$TOOL_HOME/genre.py" current 2>/dev/null)
echo "题材：$GENRE　（详见 工具/genres/$GENRE.md；切换 nv genre set <题材>）"
echo "→ 写作/审计按此题材语域、禁词、爽点结构走；写前可 nv context $AT --mode write 取分层写作包。"

echo ""
echo "==================== ✅ 工作台就绪 ===================="
echo "接下来：按 设定/ + 上面注入的关系与动态状态写正文；"
echo "写完跑 nv archive <章> 提取状态变更 → nv diff/apply 回写账本，再更 进度.md。"
echo "（大事件章可先 nv sim --persist --location <地> 预演世界反应；不确定走向开 nv council。）"

#!/usr/bin/env bash
# 一键启动 VN 剧本工作室：自动挑一个 VN 项目并起服务（被 .bat / 快捷方式调用）。
export PATH="/c/Users/ZestYi/.local/bin:$PATH"
export PYTHONUTF8=1
HOME0="H:/小说"
PORT="${1:-8771}"
PROJ=""
LAST="H:/小说/工具/.vn_last"
[ -f "$LAST" ] && PROJ="$(cat "$LAST" 2>/dev/null)"
# 上次项目无效 → 找第一个含 剧本/ 的目录
if [ -z "$PROJ" ] || [ ! -d "$PROJ/剧本" ]; then
  PROJ=""
  for d in "$HOME0"/*/; do
    if [ -d "${d}剧本" ]; then PROJ="${d%/}"; break; fi
  done
fi
# 还没有 → 建一个空的剧本项目，进去就是新建向导
[ -z "$PROJ" ] && { PROJ="$HOME0/新书-我的剧本"; mkdir -p "$PROJ/剧本" "$PROJ/.nv"; }
echo "启动工作室：$PROJ  端口 $PORT"
exec bash "H:/小说/工具/nv" --project "$PROJ" vn serve --port "$PORT"

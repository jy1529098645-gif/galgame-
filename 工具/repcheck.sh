#!/usr/bin/env bash
# repcheck —— 量化"自我重复/AI-tic"检测。单章看不出、合起来才现形的通病。
# 用法： bash 工具/repcheck.sh            # 检测全部章节
#        bash 工具/repcheck.sh 49 64      # 只检测第49-64章
set -uo pipefail
cd "H:/小说"

LO="${1:-1}"; HI="${2:-999}"
F=""
for f in 章节/第0*.md; do
  case "$f" in *_v1*) continue;; esac
  n=$(basename "$f" | grep -oE '[0-9]+' | head -1); n=$((10#$n))
  [ "$n" -ge "$LO" ] && [ "$n" -le "$HI" ] && F="$F $f"
done
TOT=$(echo $F | wc -w)
echo "=== 重复检测：第${LO}-${HI}章，共 ${TOT} 章 ==="

echo ""
echo "【招牌意象/母题 出现章数占比】(过半=过度依赖，应留白)"
for w in "不能忘的事" "册子" "吊坠" "那片海" "门后" "墨绿" "代价" "光明神"; do
  c=$(grep -l "$w" $F 2>/dev/null | wc -l)
  pct=$(( c*100/TOT ))
  flag=""; [ "$pct" -ge 50 ] && flag="  ⚠偏高"
  printf "  %-12s %2d/%d 章 (%d%%)%s\n" "$w" "$c" "$TOT" "$pct" "$flag"
done

echo ""
echo "【微动作 tic 总次数】(均>1.2/章 = 过载，需去重/替换)"
for w in "攥" "顿了顿" "喉咙" "沉默" "脊背" "心口" "怔" "抿"; do
  n=$(grep -oh "$w" $F 2>/dev/null | wc -l)
  per=$(awk "BEGIN{printf \"%.1f\", $n/$TOT}")
  flag=""; awk "BEGIN{exit !($n/$TOT>1.2)}" && flag="  ⚠过载"
  printf "  %-8s %4d 次  (%s/章)%s\n" "$w" "$n" "$per" "$flag"
done

echo ""
echo "【章尾收法套路】"
cnt=0; for f in $F; do tail -3 "$f" | grep -qE "没(说|动|出声|应|回头|再|出息)" && cnt=$((cnt+1)); done
echo "  以'没X'式克制留白收尾：约 $cnt/$TOT 章 $([ $((cnt*100/TOT)) -ge 25 ] && echo '  ⚠成套路')"

echo ""
echo "提示：⚠项需在精修/续写时压降；母题应'重场景重击、平时留白'，微动作一章最多一次。"

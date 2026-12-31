#!/usr/bin/env bash
# ==============================================================================
# 仓库统一校验入口（canonical）：逐个执行 test/verify_*.py 回归脚本
#
# 用法：
#   bash test/run.sh            # 跑默认校验（服务没启动的用例自动 SKIP）
#   bash test/run.sh --all      # 额外跑 verify_full_sql.py（会调智能搜索接口，较慢）
#   PY=/usr/bin/python3 bash test/run.sh
#
# 说明：
#   - 这些脚本是「脚本式回归校验」（不是 pytest），每个脚本自己会打印 PASS/FAIL，
#     全部通过时退出码 0，任一失败退出码 1；
#   - 脚本会临时改写库里的测试数据，跑完自动还原（见各自文件的 finally 块）；
#   - 依赖本机服务：music 4002、circle 4004、pay 4012、网关 4000（部分用例需要）。
# ==============================================================================
set -uo pipefail

# 不继承外部 PYTHONPATH：外部环境（如 Hermes 的 agent 包）会遮蔽仓库里的同名包（agent/music/pay）
unset PYTHONPATH

cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"

RUN_ALL=0
[[ "${1:-}" == "--all" ]] && RUN_ALL=1

pass=0
fail=0
skip=0
failed=()

port_open() { (echo > /dev/tcp/127.0.0.1/"$1") >/dev/null 2>&1; }

# run_case <脚本名> <依赖端口(逗号分隔)> [ENV=VAL ...]
run_case() {
  local name="$1" ports="$2"
  shift 2
  local p missing=""
  if [[ -n "$ports" ]]; then
    local ps=()
    IFS=',' read -ra ps <<< "$ports"
    for p in "${ps[@]}"; do
      [[ -z "$p" ]] && continue
      port_open "$p" || missing="$missing $p"
    done
  fi
  if [[ -n "$missing" ]]; then
    printf "SKIP  %-34s 服务未启动，缺端口:%s\n" "$name" "$missing"
    skip=$((skip + 1))
    return
  fi

  local out
  if out=$(env "$@" "$PY" "test/$name" 2>&1); then
    local n
    n=$(printf '%s\n' "$out" | grep -c '^ *PASS' || true)
    printf "PASS  %-34s %s 条断言\n" "$name" "$n"
    pass=$((pass + 1))
  else
    printf "FAIL  %-34s\n" "$name"
    printf '%s\n' "$out" | grep -E 'FAIL|RESULT|Traceback|Error' | sed 's/^/        /'
    fail=$((fail + 1))
    failed+=("$name")
  fi
}

echo "=== 回归校验（入口：test/run.sh）==="

# SQL 条件校验白名单（纯本地校验，不需要服务）：create_time/update_time 不误伤、UNION 整词禁止、表名严格白名单
run_case verify_sql_condition_validator.py ""

# 会话列表 / 会话详情（chat_history 按 chat_id 分组 + 轮次分页，只查 tenant_id=music）
run_case verify_agent_chat_session.py  4010 AGENT_URL=http://127.0.0.1:4010

# 音乐：分类列表 / 歌曲详情（会员掩码）/ 圈子列表
run_case verify_music_category_list.py 4002 BASE_URL=http://127.0.0.1:4002
run_case verify_music_detail.py        4002 BASE_URL=http://127.0.0.1:4002
run_case verify_recommend_music.py     4002 BASE_URL=http://127.0.0.1:4002
run_case verify_circle_list.py         4004 CIRCLE_URL=http://127.0.0.1:4004
run_case verify_vip_mask.py            4000,4002 BASE_URL=http://127.0.0.1:4000 DETAIL_BASE_URL=http://127.0.0.1:4002

# 会员（pay 模块）：套餐列表 / 用户会员情况 / 下单+支付+续费
run_case verify_vip_package_list.py    4012 BASE_URL=http://127.0.0.1:4012
run_case verify_user_vip_info.py       4012 BASE_URL=http://127.0.0.1:4012
run_case verify_vip_order.py           4012 BASE_URL=http://127.0.0.1:4012

# 单曲购买（pay 模块 7 个接口 + 已购后播放权限，music 模块掩码）
run_case verify_music_purchase.py      4012,4002 PAY_URL=http://127.0.0.1:4012 MUSIC_URL=http://127.0.0.1:4002

# ReAct 单曲购买工具（两步确认；直接调工具不调大模型，无需服务启动）
run_case verify_agent_music_tool.py    ""

# 播放类别统计（insertMusicRecord 带 categoryId 时异步 upsert 两张类别统计表）
run_case verify_play_stat_category.py  4002 BASE_URL=http://127.0.0.1:4002

# 播放时长上报（play_duration 明细 + 4 张统计表 total_play_duration）
run_case verify_play_duration.py       4002 BASE_URL=http://127.0.0.1:4002

# 可选：full_sql 落库校验（跨语言文本一致性 + 端到端，需网关 4000 与 Spring 仓库）
if [[ "$RUN_ALL" == "1" ]]; then
  run_case verify_full_sql.py 4000
  # 会真的调大模型（本地 qwen3.5:9b，一次约 20~40s），所以只在 --all 里跑
  run_case verify_agent_multi_tool.py 4010 AGENT_URL=http://127.0.0.1:4010
  run_case verify_agent_music_order.py 4010,4012,4002 AGENT_URL=http://127.0.0.1:4010
else
  printf "SKIP  %-34s 默认跳过，加 --all 才跑\n" "verify_full_sql.py"
  skip=$((skip + 1))
fi

echo
echo "=== 结果：PASS ${pass} / FAIL ${fail} / SKIP ${skip} ==="
if [[ "$fail" -gt 0 ]]; then
  echo "失败用例：${failed[*]}"
  exit 1
fi
echo "all checks passed"
exit 0

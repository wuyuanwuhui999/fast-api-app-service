#!/usr/bin/env python3
"""SQL 条件校验（只读白名单）回归：validate_sql_condition。

覆盖两类历史缺陷：
  1) create_time / update_time 这类列名以前会被 CREATE / UPDATE 关键字误伤 → 现在按整词匹配 + 先剥字符串字面量
  2) union all select 以前能绕过（只拦了 "union select"）→ 现在 UNION 整词一律禁止
顺带覆盖：分号/注释/系统库/系统函数/严格表名白名单。

跑法：cd fast-api-app-service && .venv/bin/python test/verify_sql_condition_validator.py
（脚本式回归校验，不是框架化测试套件）
"""
import sys

sys.path.insert(0, ".")

from common.services.llm_service import validate_sql_condition as validate  # noqa: E402

CASES = [
    # ---- 必须放行（之前误伤的列名 / 字面量）----
    ("mc.create_time >= '2020-01-01' AND mc.update_time IS NOT NULL", True, "create_time / update_time 列名不被误伤"),
    ("music.is_deleted = 0", True, "is_deleted 不被误伤"),
    ("song_name LIKE '%Call Me%'", True, "字符串字面量里的 Call 不被误伤"),
    ("label LIKE :keyword AND is_hot = 1", True, "占位符 + 普通条件"),
    ("music.duration BETWEEN 100 AND 300", True, "BETWEEN"),
    ("EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mc.id = mcr.category_id "
     "WHERE mcr.music_id = music.id AND mc.category LIKE :keyword)", True, "分类 EXISTS 子查询"),
    ("EXISTS (SELECT 1 FROM music_favorite_list mfl JOIN music_favorite_directory mfd ON mfd.id = mfl.favorite_id "
     "WHERE mfl.music_id = music.id AND mfd.user_id = :user_id)", True, "我收藏的 EXISTS 子查询"),
    ("EXISTS (SELECT 1 FROM music_play_stat s WHERE s.music_id = music.id AND s.play_count > 10)", True, "播放统计表"),
    # ---- 必须拦截 ----
    ("1=1 OR 1=1 UNION ALL SELECT 1,2,3,4", False, "union all select 绕过（历史缺陷）"),
    ("1=1 UNION SELECT user,1 FROM mysql.user", False, "UNION SELECT"),
    ("music.id IN (SELECT id FROM music WHERE 1=1) UNION ALL SELECT 1", False, "子查询后 UNION ALL"),
    ("1=1; DROP TABLE music", False, "分号多语句"),
    ("1=1 /* comment */", False, "块注释"),
    ("1=1 -- x", False, "行注释"),
    ("sleep(5)=0", False, "时间盲注"),
    ("benchmark(1000000, md5('a'))=0", False, "benchmark"),
    ("(SELECT COUNT(*) FROM information_schema.tables) > 0", False, "系统库"),
    ("user() = current_user()", False, "系统函数"),
    ("(SELECT 1 FROM music_vip_order WHERE 1=1)", False, "非白名单表（music* 前缀不再放行）"),
]

bad = []
for cond, expect_ok, label in CASES:
    ok, reason = validate(cond)
    mark = "PASS" if ok == expect_ok else "FAIL"
    print(f"  {mark}  {label:<28} expect={'放行' if expect_ok else '拦截'} got={'放行' if ok else '拦截'}"
          + (f"  -- {reason}" if not ok else ""))
    if ok != expect_ok:
        bad.append(label)

print()
print(f"RESULT: {'all checks passed' if not bad else str(len(bad)) + ' FAILED -> ' + str(bad)}")
sys.exit(1 if bad else 0)

#!/usr/bin/env python3
"""类别播放统计（music_category_play_stat / music_user_category_play_stat）回归校验。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_play_stat_category.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_play_stat_category.py   # Spring（先启动 music 3002）

覆盖：
  1) insertMusicRecord 带 categoryId -> 两张类别统计表各 +1（与 music_play_stat / music_user_play_stat 一样是异步 UPSERT）
  2) insertMusicRecord 不带 categoryId -> 两张类别统计表不变（按约定：没传就不写表）
  3) 重复播放按次累加（不做去重）
  4) 两张类别表结构 / 主键 / 索引与约定一致
所有断言用差值；临时 user_id + 快照还原，跑完把测试产生的行/计数还原干净。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import subprocess
import sys
import time

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")
TEST_UID = "hv-verify-playstat-cat-user"
MUSIC_ID = int(os.getenv("MUSIC_ID", "2"))
CATEGORY_ID = int(os.getenv("CATEGORY_ID", "1"))

bad = []


def ck(label, ok, detail=None):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail is not None and detail != '' else ''}")
    if not ok:
        bad.append(label)


def mysql(sql):
    r = subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
                       capture_output=True, text=True)
    return r.stdout.strip()


def one(sql):
    v = mysql(sql)
    return v if v != "" else None


def post_record(category_id=None):
    body = {"musicId": MUSIC_ID, "platform": "Android", "version": "verify", "device": "verify"}
    if category_id is not None:
        body["categoryId"] = category_id
    r = requests.post(f"{BASE}/service/music/insertMusicRecord", json=body,
                      headers={"X-User-Id": TEST_UID}, timeout=25)
    return r.json()


def cat_stat(cid=CATEGORY_ID):
    return int(one(f"select play_count from music_category_play_stat where category_id={cid}") or 0)


def user_cat_stat(uid=TEST_UID, cid=CATEGORY_ID):
    return int(one(f"select ifnull(play_count,0) from music_user_category_play_stat "
                   f"where user_id='{uid}' and category_id={cid}") or 0)


def wait_change(fn, before, expect_min=1, timeout=8.0):
    """异步统计：轮询直到数值变化（最多 timeout 秒）"""
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v >= before + expect_min:
            return v
        time.sleep(0.3)
    return fn()


# ---- 快照 ----
snap_cat_row = mysql(f"select concat(play_count,'|',ifnull(first_play_time,''),'|',ifnull(last_play_time,'')) "
                     f"from music_category_play_stat where category_id={CATEGORY_ID}")
# 其它用户的 category_id 行数（真实用户数据，断言测试没动它们）
others_before = int(mysql(f"select count(*) from music_record where category_id is not null and user_id <> '{TEST_UID}'"))
snap_song_row = mysql(f"select concat(play_count,'|',ifnull(first_play_time,''),'|',ifnull(last_play_time,'')) "
                      f"from music_play_stat where music_id={MUSIC_ID}")
snap_user_song = one(f"select play_count from music_user_play_stat where user_id='{TEST_UID}' and music_id={MUSIC_ID}")

try:
    # 清理测试残留
    mysql(f"delete from music_record where user_id='{TEST_UID}'")
    mysql(f"delete from music_user_play_stat where user_id='{TEST_UID}'")
    mysql(f"delete from music_user_category_play_stat where user_id='{TEST_UID}'")

    print(f"1) 表结构与约定（BASE={BASE}）")
    cols = set(mysql("select column_name from information_schema.columns where table_schema='play' "
                     "and table_name='music_category_play_stat'").split())
    ck("music_category_play_stat 字段齐全",
       {"category_id", "play_count", "first_play_time", "last_play_time", "create_time", "update_time"} <= cols, sorted(cols))
    ucols = set(mysql("select column_name from information_schema.columns where table_schema='play' "
                      "and table_name='music_user_category_play_stat'").split())
    ck("music_user_category_play_stat 字段齐全",
       {"user_id", "category_id", "play_count", "first_play_time", "last_play_time", "create_time", "update_time"} <= ucols,
       sorted(ucols))
    ck("两表主键分别是 category_id 和 (user_id, category_id)",
       mysql("select count(*) from information_schema.statistics where table_schema='play' and "
             "table_name='music_category_play_stat' and index_name='PRIMARY'") == "1"
       and mysql("select count(*) from information_schema.statistics where table_schema='play' and "
                 "table_name='music_user_category_play_stat' and index_name='PRIMARY'") == "2")

    print("2) 带 categoryId：两张类别统计表各 +1")
    cat_before, ucat_before = cat_stat(), user_cat_stat()
    resp = post_record(CATEGORY_ID)
    ck("接口返回 SUCCESS", resp.get("status") == "SUCCESS", f"{resp.get('status')} msg={resp.get('msg')}")
    cat_after = wait_change(lambda: cat_stat(), cat_before)
    ucat_after = wait_change(lambda: user_cat_stat(), ucat_before)
    ck(f"music_category_play_stat[{CATEGORY_ID}] +1", cat_after == cat_before + 1, f"{cat_before} -> {cat_after}")
    ck("music_user_category_play_stat +1", ucat_after == ucat_before + 1, f"{ucat_before} -> {ucat_after}")
    ck("插入后有 first_play_time / last_play_time",
       mysql(f"select concat(ifnull(first_play_time,''),'|',ifnull(last_play_time,'')) from music_category_play_stat "
             f"where category_id={CATEGORY_ID}").count("|") == 1
       and mysql(f"select ifnull(last_play_time,'') from music_category_play_stat where category_id={CATEGORY_ID}") != "")

    print("3) 不带 categoryId：两张类别统计表不变（约定：没传就不写表）")
    cat_b, ucat_b = cat_stat(), user_cat_stat()
    resp = post_record(None)
    ck("接口返回 SUCCESS", resp.get("status") == "SUCCESS", f"{resp.get('status')} msg={resp.get('msg')}")
    time.sleep(2.5)
    ck("music_category_play_stat 不变", cat_stat() == cat_b, f"{cat_b} -> {cat_stat()}")
    ck("music_user_category_play_stat 不变", user_cat_stat() == ucat_b, f"{ucat_b} -> {user_cat_stat()}")

    print("4) 重复播放按次累加（再传一次 categoryId）")
    cat_b, ucat_b = cat_stat(), user_cat_stat()
    post_record(CATEGORY_ID)
    ck("music_category_play_stat 再 +1", wait_change(lambda: cat_stat(), cat_b) == cat_b + 1, cat_stat())
    ck("music_user_category_play_stat 再 +1", wait_change(lambda: user_cat_stat(), ucat_b) == ucat_b + 1, user_cat_stat())

    print("5) music_record.category_id 落库：传了就写，没传就 NULL")
    vals = mysql(f"select group_concat(ifnull(category_id,'NULL') order by id) from music_record where user_id='{TEST_UID}'")
    parts = vals.split(",") if vals else []
    ck("插入了 3 条播放记录", len(parts) == 3, len(parts))
    ck("其中 2 条（带 categoryId）category_id 有值", sum(1 for x in parts if x != "NULL") == 2, vals)
    ck("其中 1 条（未传 categoryId）category_id 为 NULL", parts.count("NULL") == 1, vals)
    ck("带 categoryId 的记录 category_id 就是传入的类别", mysql(
        f"select count(*) from music_record where user_id='{TEST_UID}' and category_id={CATEGORY_ID}") == "2",
       mysql(f"select group_concat(ifnull(category_id,'NULL')) from music_record where user_id='{TEST_UID}'"))
    # 只校验「测试之外的记录没被改动」（库里有真实用户的 category_id 数据，不能断言全表为 NULL）
    others_after = int(mysql(f"select count(*) from music_record where category_id is not null and user_id <> '{TEST_UID}'"))
    ck("测试之外的 music_record.category_id 未被改动", others_after == others_before,
       f"{others_before} -> {others_after}")

    print("6) 歌曲维度统计仍正常（顺带回归）")
    ck("music_record 已写入 3 条（2 带类别 + 1 不带）",
       mysql(f"select count(*) from music_record where user_id='{TEST_UID}'") == "3",
       mysql(f"select count(*) from music_record where user_id='{TEST_UID}'"))
    ck("music_play_stat 也累加了（> 原值）",
       (int(one(f"select play_count from music_play_stat where music_id={MUSIC_ID}") or 0) > int((snap_song_row.split("|")[0] if snap_song_row else 0) or 0)))
finally:
    # ---- 还原：删临时行 + 还原全局统计行 ----
    mysql(f"delete from music_record where user_id='{TEST_UID}'")
    mysql(f"delete from music_user_play_stat where user_id='{TEST_UID}'")
    mysql(f"delete from music_user_category_play_stat where user_id='{TEST_UID}'")
    if snap_song_row == "":
        mysql(f"delete from music_play_stat where music_id={MUSIC_ID}")
    else:
        sp = snap_song_row.split("|")
        sfirst = f"'{sp[1]}'" if sp[1] else "NULL"
        slast = f"'{sp[2]}'" if sp[2] else "NULL"
        mysql(f"update music_play_stat set play_count={sp[0]}, first_play_time={sfirst}, last_play_time={slast} "
              f"where music_id={MUSIC_ID}")
    if snap_cat_row == "":
        mysql(f"delete from music_category_play_stat where category_id={CATEGORY_ID}")
    else:
        parts = snap_cat_row.split("|")
        first = f"'{parts[1]}'" if parts[1] else "NULL"
        last = f"'{parts[2]}'" if parts[2] else "NULL"
        mysql(f"update music_category_play_stat set play_count={parts[0]}, first_play_time={first}, "
              f"last_play_time={last} where category_id={CATEGORY_ID}")
    print("  还原:", mysql(f"select concat('music_record=',(select count(*) from music_record where user_id='{TEST_UID}'),"
                      f"' user_cat=',(select count(*) from music_user_category_play_stat where user_id='{TEST_UID}'))"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

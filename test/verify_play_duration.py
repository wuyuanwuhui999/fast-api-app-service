#!/usr/bin/env python3
"""播放时长上报（play_duration / total_play_duration）回归校验。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_play_duration.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_play_duration.py   # Spring（先启动 music 3002）

覆盖：
  1) insertMusicRecord 返回插入的记录（data.id 即 music_record.id，playDuration=0）
  2) 上报 playDuration：music_record.play_duration 覆盖更新（只增不减）+ 4 张统计表 total_play_duration 按差值累加（play_count 不变）
  3) 重复上报同值幂等（addedDuration=0）；上报更小值不回退；超过 music.duration 被截断
  4) 没传 categoryId 的记录：只更新「用户×歌」「歌」两张表
  5) 越权 recordId / 不存在的 recordId / 负数时长 -> FAIL
所有断言用差值 + 快照还原，跑完把测试数据清干净。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import subprocess
import sys
import time

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")
TEST_UID = "hv-verify-play-duration-user"
OTHER_UID = "hv-verify-play-duration-other"
MUSIC_ID = int(os.getenv("MUSIC_ID", "19"))      # music 19：duration=256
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


def num(sql):
    v = one(sql)
    return int(v) if v not in (None, "") else 0


def insert_record(category_id=None, uid=TEST_UID):
    body = {"musicId": MUSIC_ID, "platform": "Android", "version": "verify", "device": "verify"}
    if category_id is not None:
        body["categoryId"] = category_id
    return requests.post(f"{BASE}/service/music/insertMusicRecord", json=body,
                         headers={"X-User-Id": uid}, timeout=25).json()


def report_duration(record_id, duration, uid=TEST_UID):
    return requests.post(f"{BASE}/service/music/updateMusicRecordPlayDuration",
                         json={"recordId": record_id, "playDuration": duration},
                         headers={"X-User-Id": uid}, timeout=25).json()


# 4 张统计表的读取
def stat_user_song(uid=TEST_UID):
    return (num(f"select total_play_duration from music_user_play_stat where user_id='{uid}' and music_id={MUSIC_ID}"),
            num(f"select ifnull(play_count,0) from music_user_play_stat where user_id='{uid}' and music_id={MUSIC_ID}"))


def stat_song():
    return (num(f"select total_play_duration from music_play_stat where music_id={MUSIC_ID}"),
            num(f"select play_count from music_play_stat where music_id={MUSIC_ID}"))


def stat_cat():
    return (num(f"select total_play_duration from music_category_play_stat where category_id={CATEGORY_ID}"),
            num(f"select play_count from music_category_play_stat where category_id={CATEGORY_ID}"))


def stat_user_cat(uid=TEST_UID):
    return (num(f"select total_play_duration from music_user_category_play_stat where user_id='{uid}' and category_id={CATEGORY_ID}"),
            num(f"select play_count from music_user_category_play_stat where user_id='{uid}' and category_id={CATEGORY_ID}"))


def record_duration(record_id):
    return num(f"select play_duration from music_record where id={record_id}")


def wait_until(fn, timeout=8.0):
    """等异步统计落地：直到 fn() 不再变化（连续两次相同）"""
    end = time.time() + timeout
    prev = fn()
    while time.time() < end:
        time.sleep(0.4)
        cur = fn()
        if cur == prev:
            return cur
        prev = cur
    return prev


# ---------- 快照（全局行）----------
snap_song = mysql(f"select concat(total_play_duration,'|',play_count,'|',ifnull(first_play_time,''),'|',ifnull(last_play_time,'')) "
                  f"from music_play_stat where music_id={MUSIC_ID}")
snap_cat = mysql(f"select concat(total_play_duration,'|',play_count,'|',ifnull(first_play_time,''),'|',ifnull(last_play_time,'')) "
                 f"from music_category_play_stat where category_id={CATEGORY_ID}")

try:
    # 清理测试残留
    for uid in (TEST_UID, OTHER_UID):
        mysql(f"delete from music_record where user_id='{uid}'")
        mysql(f"delete from music_user_play_stat where user_id='{uid}'")
        mysql(f"delete from music_user_category_play_stat where user_id='{uid}'")

    print(f"1) insertMusicRecord 返回插入的记录（BASE={BASE}）")
    resp = insert_record(CATEGORY_ID)
    ck("接口返回 SUCCESS", resp.get("status") == "SUCCESS", resp.get("msg"))
    data = resp.get("data")
    ck("data 是插入的记录对象（不再是纯 id）", isinstance(data, dict), type(data).__name__)
    rid = (data or {}).get("id")
    ck("data.id 是 music_record.id", isinstance(rid, int) and rid > 0, rid)
    ck("data.musicId / categoryId / userId 对得上",
       (data or {}).get("musicId") == MUSIC_ID and (data or {}).get("categoryId") == CATEGORY_ID
       and (data or {}).get("userId") == TEST_UID, data if not data else {k: data.get(k) for k in ("musicId", "categoryId", "userId")})
    ck("新记录 playDuration=0", (data or {}).get("playDuration") == 0, (data or {}).get("playDuration"))
    ck("DB 里该记录 play_duration=0", record_duration(rid) == 0)
    wait_until(lambda: stat_song())

    print("2) 上报 playDuration=60：明细覆盖 + 4 张统计表累加（play_count 不变）")
    us_before, song_before, cat_before, ucat_before = stat_user_song(), stat_song(), stat_cat(), stat_user_cat()
    r = report_duration(rid, 60)
    ck("接口返回 SUCCESS", r.get("status") == "SUCCESS", r.get("msg"))
    ck("addedDuration = 60", (r.get("data") or {}).get("addedDuration") == 60, r.get("data"))
    ck("music_record.play_duration = 60", record_duration(rid) == 60, record_duration(rid))
    us_after = wait_until(stat_user_song)
    ck("music_user_play_stat.total_play_duration +60", us_after[0] == us_before[0] + 60, f"{us_before[0]} -> {us_after[0]}")
    ck("music_user_play_stat.play_count 不变", us_after[1] == us_before[1], f"{us_before[1]} -> {us_after[1]}")
    ck("music_play_stat.total_play_duration +60", wait_until(stat_song)[0] == song_before[0] + 60, wait_until(stat_song)[0])
    ck("music_category_play_stat.total_play_duration +60", wait_until(stat_cat)[0] == cat_before[0] + 60, wait_until(stat_cat)[0])
    ck("music_user_category_play_stat.total_play_duration +60", wait_until(stat_user_cat)[0] == ucat_before[0] + 60, wait_until(stat_user_cat)[0])
    ck("3 张表 play_count 都没被时长上报改动",
       stat_song()[1] == song_before[1] and stat_cat()[1] == cat_before[1] and stat_user_cat()[1] == ucat_before[1])

    print("3) 幂等 / 只增不减 / 上限截断")
    totals_before = (stat_user_song()[0], stat_song()[0], stat_cat()[0], stat_user_cat()[0])
    r = report_duration(rid, 60)
    ck("重复上报 60：addedDuration=0 且提示已是最新",
       r.get("status") == "SUCCESS" and (r.get("data") or {}).get("addedDuration") == 0 and "已是最新" in (r.get("msg") or ""),
       f"msg={r.get('msg')} data={r.get('data')}")
    r = report_duration(rid, 30)
    ck("上报更小值 30：不回退（addedDuration=0）", (r.get("data") or {}).get("addedDuration") == 0 and record_duration(rid) == 60,
       f"play_duration={record_duration(rid)}")
    time.sleep(1.5)
    ck("幂等/回退都没改动统计表", (stat_user_song()[0], stat_song()[0], stat_cat()[0], stat_user_cat()[0]) == totals_before, totals_before)

    r = report_duration(rid, 100)
    ck("上报 100：只加差值 40", (r.get("data") or {}).get("addedDuration") == 40, r.get("data"))
    ck("music_record.play_duration = 100", record_duration(rid) == 100)
    ck("music_user_play_stat 再加 40", wait_until(stat_user_song)[0] == totals_before[0] + 40, wait_until(stat_user_song)[0])

    music_total = num(f"select duration from music where id={MUSIC_ID}")
    r = report_duration(rid, music_total + 9999)
    ck(f"超过歌曲总时长（{music_total}s）被截断到 {music_total}",
       record_duration(rid) == music_total and (r.get("data") or {}).get("playDuration") == music_total,
       f"play_duration={record_duration(rid)} data={r.get('data')}")
    ck("截断后差值也按截断值算", (r.get("data") or {}).get("addedDuration") == music_total - 100, r.get("data"))

    print("4) 没传 categoryId 的记录：只更新「用户×歌」「歌」两张表")
    resp2 = insert_record(None)
    rid2 = (resp2.get("data") or {}).get("id")
    ck("第二条记录（无类别）插入成功", resp2.get("status") == "SUCCESS" and isinstance(rid2, int), resp2.get("msg"))
    wait_until(lambda: stat_user_song())
    cat_pair_before = (stat_cat()[0], stat_user_cat()[0])
    song_before2 = stat_song()[0]
    r = report_duration(rid2, 45)
    ck("上报 45 成功", r.get("status") == "SUCCESS" and (r.get("data") or {}).get("addedDuration") == 45, r.get("data"))
    ck("music_play_stat 仍在累加", wait_until(stat_song)[0] == song_before2 + 45, wait_until(stat_song)[0])
    ck("music_record.play_duration = 45", record_duration(rid2) == 45)
    time.sleep(2.0)
    ck("两张类别统计表没变化（categoryId 为空）", (stat_cat()[0], stat_user_cat()[0]) == cat_pair_before,
       f"{(stat_cat()[0], stat_user_cat()[0])} vs {cat_pair_before}")

    print("5) 异常输入")
    r = report_duration(rid, 25, uid=OTHER_UID)
    ck("别人的 recordId 上报 -> 不算成功（记录不存在）",
       r.get("status") != "SUCCESS" or "不存在" in (r.get("msg") or "") or (r.get("data") or {}).get("addedDuration") == 0,
       f"status={r.get('status')} msg={r.get('msg')}")
    ck("越权上报没有改动该记录 play_duration", record_duration(rid) == music_total, record_duration(rid))
    r = report_duration(999999999, 30)
    ck("不存在的 recordId -> FAIL", r.get("status") == "FAIL", f"status={r.get('status')} msg={r.get('msg')}")
    r = report_duration(rid, -5)
    ck("负数时长 -> FAIL", r.get("status") == "FAIL", f"status={r.get('status')} msg={r.get('msg')}")

finally:
    # ---------- 还原 ----------
    for uid in (TEST_UID, OTHER_UID):
        mysql(f"delete from music_record where user_id='{uid}'")
        mysql(f"delete from music_user_play_stat where user_id='{uid}'")
        mysql(f"delete from music_user_category_play_stat where user_id='{uid}'")

    def restore(table, key_col, key_val, snap):
        if snap == "":
            mysql(f"delete from {table} where {key_col}={key_val}")
        else:
            p = snap.split("|")
            first = f"'{p[2]}'" if p[2] else "NULL"
            last = f"'{p[3]}'" if p[3] else "NULL"
            mysql(f"update {table} set total_play_duration={p[0]}, play_count={p[1]}, "
                  f"first_play_time={first}, last_play_time={last} where {key_col}={key_val}")

    restore("music_play_stat", "music_id", MUSIC_ID, snap_song)
    restore("music_category_play_stat", "category_id", CATEGORY_ID, snap_cat)
    left = mysql(
        "select concat('music_record=',(select count(*) from music_record where user_id='%s'),"
        "', user_stat=',(select count(*) from music_user_play_stat where user_id='%s'),"
        "', user_cat=',(select count(*) from music_user_category_play_stat where user_id='%s'))"
        % (TEST_UID, TEST_UID, TEST_UID))
    print("  还原:", left)

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

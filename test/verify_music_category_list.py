#!/usr/bin/env python3
"""getMusicListByCategoryId（按分类取音乐列表）回归校验：分页不重复 / 条数正确 / 排序稳定。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_music_category_list.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_music_category_list.py   # Spring（先启动 music 3002）

背景：music_like 曾出现同一 (music_id, user_id) 重复行，列表 SQL LEFT JOIN music_like 会把同一首歌扇出成多行
（第 1、2 条一模一样、一页返回 21 条）。已做两件事：删重复行 + 加唯一键 uk_music_user(music_id,user_id)，
列表 SQL 也改成 DISTINCT 子查询兜底。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import sys
from collections import Counter

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")
UID = os.getenv("USER_ID", "f71d6c016fa94cd29f9db53f71ec7b62")
CATEGORY_ID = int(os.getenv("CATEGORY_ID", "1"))
PAGE_SIZE = 20

bad = []


def ck(label, ok, detail=None):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail is not None and detail != '' else ''}")
    if not ok:
        bad.append(label)


def api(page, size=PAGE_SIZE):
    r = requests.get(f"{BASE}/service/music/getMusicListByCategoryId",
                     params={"categoryId": CATEGORY_ID, "pageNum": page, "pageSize": size},
                     headers={"X-User-Id": UID}, timeout=25)
    return r.json()


print(f"1) 第 1 页（BASE={BASE}，categoryId={CATEGORY_ID}, pageSize={PAGE_SIZE}）")
d1 = api(1)
data1 = d1.get("data") or []
ids1 = [m.get("id") for m in data1]
ck("status=SUCCESS", d1.get("status") == "SUCCESS", d1.get("status"))
ck(f"返回条数 = pageSize（{PAGE_SIZE} 条，不再是 21 条）", len(data1) == PAGE_SIZE, len(data1))
dups = {k: v for k, v in Counter(ids1).items() if v > 1}
ck("第 1 页没有重复歌曲（原来第 1/2 条都是 id=19）", not dups, dups)
ck("total >= 条数（total 仍为分类总数）", (d1.get("total") or 0) >= len(data1), d1.get("total"))

print("2) 分页不重叠 + 排序稳定")
d2 = api(2)
ids2 = [m.get("id") for m in (d2.get("data") or [])]
ck("第 2 页条数 = pageSize", len(ids2) == PAGE_SIZE, len(ids2))
ck("第 1/2 页没有交集", not (set(ids1) & set(ids2)), sorted(set(ids1) & set(ids2)))
d1b = api(1)
ck("同一页重复请求顺序一致（排序稳定）", [m.get("id") for m in (d1b.get("data") or [])] == ids1)

print("3) 点赞状态与会员字段")
ck("每首歌都有 isLike（0/1）与 duration", all(m.get("isLike") in (0, 1) and m.get("duration") is not None for m in data1))
ck("列表不返回播放地址（localPlayUrl / playUrl）",
   all("localPlayUrl" not in m and "playUrl" not in m for m in data1))

print("4) 数据库兜底：music_like 无重复 (music_id, user_id)")
import subprocess
out = subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e",
                      "select count(*) from (select music_id, user_id from music_like group by music_id, user_id having count(*)>1) x;"],
                     capture_output=True, text=True).stdout.strip()
ck("music_like 没有重复行", out == "0", out)
idx = subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e",
                      "select count(*) from information_schema.statistics where table_schema='play' and table_name='music_like' and index_name='uk_music_user';"],
                     capture_output=True, text=True).stdout.strip()
ck("music_like 有唯一索引 uk_music_user", idx == "2", idx)

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

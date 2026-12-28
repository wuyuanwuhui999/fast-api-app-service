#!/usr/bin/env python3
"""getRecommendMusic（猜你喜欢/播放热度榜）回归校验。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_recommend_music.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_recommend_music.py   # Spring（先启动 music 3002）

覆盖：
  1) 数据源：music_play_stat 取 musicId 关联 music，按 play_count 降序分页（与 DB 真值逐条比对）
  2) 分页：pageNum / pageSize 生效，翻页不重叠，排序稳定
  3) total：返回总条数（= 同一套 JOIN 的 COUNT(*)），与 DB 一致
  4) 出参：每条含 isLike / duration，且列表不返回播放地址（无 localPlayUrl / playUrl）
  5) pageSize 上限 500；pageNum < 1 当第 1 页处理
（脚本式回归校验，不是框架化测试套件；只读，不需要还原数据）
"""
import os
import subprocess
import sys

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")
UID = os.getenv("USER_ID", "f71d6c016fa94cd29f9db53f71ec7b62")

bad = []


def ck(label, ok, detail=None):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail is not None and detail != '' else ''}")
    if not ok:
        bad.append(label)


def mysql(sql):
    return subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
                          capture_output=True, text=True).stdout.strip()


def api(page_num, page_size, uid=UID):
    r = requests.get(f"{BASE}/service/music/getRecommendMusic",
                     params={"pageNum": page_num, "pageSize": page_size},
                     headers={"X-User-Id": uid}, timeout=30)
    return r.json()


def truth(start, size):
    out = mysql(
        "select m.id from music_play_stat s join music m on m.id = s.music_id "
        "order by s.play_count desc, m.create_time asc, m.id asc limit %d, %d" % (start, size))
    return [int(x) for x in out.split("\n") if x.strip()]


total_db = int(mysql("select count(*) from music_play_stat s join music m on m.id = s.music_id"))
print(f"1) 第 1 页（BASE={BASE}，DB 总数={total_db}）")
r1 = api(1, 5)
ck("status=SUCCESS", r1.get("status") == "SUCCESS", r1.get("status"))
ck("total 字段返回总数且与 DB 一致", r1.get("total") == total_db, f"total={r1.get('total')} db={total_db}")
ids1 = [x.get("id") for x in (r1.get("data") or [])]
ck("第 1 页按 play_count 降序（与 DB 真值逐条一致）", ids1 == truth(0, 5), f"{ids1} vs {truth(0, 5)}")
ck("页大小生效（5 条）", len(ids1) == 5, len(ids1))

print("2) 分页：翻页不重叠、排序稳定、末尾页")
r2 = api(2, 5)
ids2 = [x.get("id") for x in (r2.get("data") or [])]
ck("第 2 页 = DB offset 5 的真值", ids2 == truth(5, 5), f"{ids2} vs {truth(5, 5)}")
ck("第 1/2 页无交集", not (set(ids1) & set(ids2)), sorted(set(ids1) & set(ids2)))
ck("同一页重复请求顺序一致", [x.get("id") for x in (api(1, 5).get("data") or [])] == ids1)

last_page = total_db // 20 + 1
r_last = api(last_page, 20)
ids_last = [x.get("id") for x in (r_last.get("data") or [])]
ck(f"末尾页（第 {last_page} 页，pageSize=20）与 DB 一致", ids_last == truth((last_page - 1) * 20, 20),
   f"{len(ids_last)} 条")
r_over = api(total_db + 100, 20)
ck("超出范围的页码返回空列表（total 仍在）",
   (r_over.get("data") or []) == [] and r_over.get("total") == total_db, f"data={r_over.get('data')} total={r_over.get('total')}")

print("3) 出参字段")
first = (r1.get("data") or [{}])[0]
ck("每条都有 isLike（0/1）", all(x.get("isLike") in (0, 1) for x in (r1.get("data") or [])))
ck("每条都有 duration", all(x.get("duration") is not None for x in (r1.get("data") or [])))
ck("每条都有 songName / authorName", all(x.get("songName") and x.get("authorName") is not None for x in (r1.get("data") or [])))
ck("列表不返回播放地址（无 localPlayUrl / playUrl）",
   all("localPlayUrl" not in x and "playUrl" not in x for x in (api(1, 20).get("data") or [])))
top1 = mysql("select m.id from music_play_stat s join music m on m.id = s.music_id "
             "order by s.play_count desc, m.create_time asc, m.id asc limit 1")
ck("第一条 = DB 里播放次数最高的歌", str(first.get("id")) == str(top1), f"api={first.get('id')} db={top1}")

print("4) 参数边界")
r_big = api(1, 600)
ck("pageSize=600 被限制到 500 以内", len(r_big.get("data") or []) <= 500, len(r_big.get("data") or []))
r_zero = api(0, 5)
ck("pageNum=0 当第 1 页处理", [x.get("id") for x in (r_zero.get("data") or [])] == ids1,
   [x.get("id") for x in (r_zero.get("data") or [])])
r_def = requests.get(f"{BASE}/service/music/getRecommendMusic", headers={"X-User-Id": UID}, timeout=30).json()
ck("不传分页参数也能返回（默认 pageNum=1, pageSize=10）",
   r_def.get("status") == "SUCCESS" and len(r_def.get("data") or []) == 10, len(r_def.get("data") or []))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

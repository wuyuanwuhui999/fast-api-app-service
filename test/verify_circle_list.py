#!/usr/bin/env python3
"""getCircleListByType（音乐圈/电影圈列表）回归校验。

跑法：
    cd fast-api-app-service && CIRCLE_URL=http://127.0.0.1:4004 .venv/bin/python test/verify_circle_list.py   # FastAPI circle
    cd fast-api-app-service && CIRCLE_URL=http://127.0.0.1:3004 .venv/bin/python test/verify_circle_list.py   # Spring circle（需先启动）

背景：music 表早先删掉了 permission 列（会员限制改用 need_vip），
原来 circle 列表 SQL 里 `case when 0 >= m.permission ...` 会报 Unknown column，异常被吞 → data 返回空数组。
现在的规则：music_play_url 恒为 null；免费歌（need_vip=0）下发 music_local_play_url / music_lyrics；
会员歌不下发播放地址（走 getMusicDetail 按会员身份下发）。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import sys

import requests

BASE = os.getenv("CIRCLE_URL", "http://127.0.0.1:4004")
UID = os.getenv("USER_ID", "f71d6c016fa94cd29f9db53f71ec7b62")
bad = []


def ck(label, ok, detail=None):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail is not None else ''}")
    if not ok:
        bad.append(label)


def api(t, page=1, size=5):
    r = requests.get(f"{BASE}/service/circle/getCircleListByType",
                     params={"type": t, "pageNum": page, "pageSize": size},
                     headers={"X-User-Id": UID}, timeout=30)
    return r.json()


print(f"1) MUSIC 列表（{BASE}）")
d = api("MUSIC")
data = d.get("data") or []
ck("status=SUCCESS", d.get("status") == "SUCCESS", f"{d.get('status')} msg={d.get('msg')}")
ck("data 非空（原来因为 m.permission 报错被吞成空数组）", len(data) > 0, f"{len(data)} 条 / total={d.get('total')}")
ck("分页条数不超过 pageSize=5", len(data) <= 5, len(data))
ck("total 与分页一致（total >= 条数）", (d.get("total") or 0) >= len(data), d.get("total"))
ck("type 全为 MUSIC", all(c.get("type") == "MUSIC" for c in data), {c.get("type") for c in data})
ck("关联歌曲信息有值（musicSongName 非空）", all(c.get("musicSongName") for c in data),
   [c.get("musicSongName") for c in data][:3])
ck("musicPlayUrl 恒为 null（不下发第三方远程地址）", all(c.get("musicPlayUrl") is None for c in data),
   [c.get("musicPlayUrl") for c in data])
ck("免费歌下发 musicLocalPlayUrl（至少一条有值）", any(c.get("musicLocalPlayUrl") for c in data),
   [bool(c.get("musicLocalPlayUrl")) for c in data])
ck("userId / username 关联正常（至少一条有值）", any(c.get("username") for c in data),
   [c.get("username") for c in data][:3])
ck("点赞/评论数组字段存在", all(isinstance(c.get("circleLikes"), list) and isinstance(c.get("circleComments"), list) for c in data))

print("2) MUSIC 第 2 页（分页不重复）")
d2 = api("MUSIC", 2, 5)
ids1 = {c.get("id") for c in data}
ids2 = {c.get("id") for c in (d2.get("data") or [])}
ck("第 2 页 status=SUCCESS", d2.get("status") == "SUCCESS")
ck("第 2 页与第 1 页无重复 id", not (ids1 & ids2), f"重复={sorted(ids1 & ids2)}")

print("3) MOVIE 列表")
dm = api("MOVIE")
ck("status=SUCCESS 且 data 非空", dm.get("status") == "SUCCESS" and len(dm.get("data") or []) > 0,
   f"total={dm.get('total')} 条数={len(dm.get('data') or [])}")
if dm.get("data"):
    c = dm["data"][0]
    # 注意：库里 circle id=1,2 的 relation_id(196010134 / 202526385) 在 movie 表里没有对应行，
    # 所以 movie 关联字段可能为 null（数据问题，非 SQL 问题）；这里只校验字段结构存在。
    ck("movie 关联字段存在（movieId / movieName / movieImg 键都在）",
       all(k in c for k in ("movieId", "movieName", "movieImg")),
       {k: c.get(k) for k in ("movieId", "movieName", "movieImg")})

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

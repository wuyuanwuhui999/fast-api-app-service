#!/usr/bin/env python3
"""音乐接口回归校验：详情接口 / 列表不返回播放地址 / 所有接口返回 duration。

跑法（FastAPI）：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_music_detail.py
跑法（Spring，先启动 music 3002）：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_music_detail.py

会临时把 music id=2 设成 need_vip=1 + 写模拟试听地址，跑完还原。
播放地址规则（B 方案）：会员/免费歌 localPlayUrl=完整地址；非会员+会员歌 localPlayUrl=null（试听地址在 localPreviewUrl）；
接口任何地方都不返回 playUrl（第三方远程地址）。
会员用户 = 库里已有 user_vip 记录的 f71d6c016fa94cd29f9db53f71ec7b62。
（脚本式回归校验，不是框架化测试套件）
"""
import os, sys, requests
from datetime import datetime, timedelta

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")
VIP_UID = "f71d6c016fa94cd29f9db53f71ec7b62"
NON_VIP_UID = "hv-verify-non-vip-user"
SONG = 2
PREVIEW = "/static/music/preview/hv-verify-detail.mp3"

import subprocess
def mysql(sql):
    return subprocess.run(["mysql","-h127.0.0.1","-uroot","-pwwq_2021","play","-N","-e",sql],
                          capture_output=True, text=True).stdout.strip()

bad = []
def ck(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' else ''}")
    if not ok: bad.append(label)

def get(path, params, uid=VIP_UID):
    r = requests.get(f"{BASE}/service/music/{path}", params=params, headers={"X-User-Id": uid}, timeout=30)
    return r.json()

def items(resp):
    d = resp.get("data")
    return d if isinstance(d, list) else []

orig = mysql(f"select concat_ws('|', need_vip, ifnull(local_preview_url,'NULL'), ifnull(local_play_url,'NULL'), price) from music where id={SONG};").splitlines()[0]
need, prev, full, orig_price = orig.split("|")
kw = mysql(f"select left(song_name, 4) from music where id={SONG};")

try:
    # 先把这首歌临时设成会员专享（带试听地址）
    mysql(f"update music set need_vip=1, local_preview_url='{PREVIEW}', price=3.50 where id={SONG};")

    print(f"1) 分类列表 getMusicListByCategoryId（BASE={BASE}）")
    r = get("getMusicListByCategoryId", {"categoryId": 68, "pageNum": 1, "pageSize": 5})
    lst = items(r)
    ck("列表非空", len(lst) > 0, f"{len(lst)} 条")
    ck("列表不返回 localPlayUrl", all("localPlayUrl" not in m for m in lst))
    ck("列表不返回 playUrl", all("playUrl" not in m for m in lst))
    ck("列表每条都有 duration", all("duration" in m for m in lst), [m.get("duration") for m in lst][:3])
    ck("列表带 needVip", all("needVip" in m for m in lst))
    ck("列表 price 也是两位小数字符串",
       all(isinstance(m.get("price"), str) and len(m.get("price").split(".")[-1]) == 2 for m in lst),
       [m.get("price") for m in lst][:3])
    ck("列表带 duration", all("duration" in m for m in lst))

    print("2) 普通搜索 searchMusic")
    r = get("searchMusic", {"keyword": kw, "pageNum": 1, "pageSize": 10})
    lst = items(r)
    ck("搜索有结果", len(lst) > 0, f"{len(lst)} 条 total={r.get('total')}")
    ck("搜索不返回 localPlayUrl / playUrl", all(("localPlayUrl" not in m and "playUrl" not in m) for m in lst))
    ck("搜索每条都有 duration", all("duration" in m for m in lst))
    hit = [m for m in lst if m.get("id") == SONG]
    ck("搜索能命中目标歌（隐藏了播放地址）", len(hit) == 1 and "localPlayUrl" not in hit[0] and hit[0].get("needVip") == 1,
       hit[0].get("needVip") if hit else "未命中")
    ck("搜索结果 price 保留两位小数（3.50 显示为字符串）", len(hit) == 1 and hit[0].get("price") == "3.50",
       hit[0].get("price") if hit else "未命中")

    print("3) 智能搜索 searchMusic(searchMode=smart，用已缓存的 周杰伦)")
    r = get("searchMusic", {"keyword": "周杰伦", "pageNum": 1, "pageSize": 5, "searchMode": "smart",
                            "modelId": mysql("select id from chat_model where disabled=0 limit 1;")})
    lst = items(r)
    ck("智能搜索有结果", len(lst) > 0, f"{len(lst)} 条 msg={r.get('msg')}")
    ck("智能搜索不返回 localPlayUrl / playUrl", all(("localPlayUrl" not in m and "playUrl" not in m) for m in lst))
    ck("智能搜索每条都有 duration", all("duration" in m for m in lst))

    print("4) 歌曲详情 getMusicDetail")
    d = get("getMusicDetail", {"musicId": SONG}, uid=VIP_UID)
    m = d.get("data") or {}
    ck("会员: status=SUCCESS", d.get("status") == "SUCCESS")
    ck("会员: localPlayUrl=完整地址", m.get("localPlayUrl") == full, m.get("localPlayUrl"))
    ck("会员: 无 isPreview", not m.get("isPreview"))
    ck("会员: 详情带 duration / needVip / isLike",
       "duration" in m and m.get("needVip") == 1 and "isLike" in m)
    ck("会员: isVip=true 且 isPurchased=false", m.get("isVip") is True and m.get("isPurchased") is False,
       f"isVip={m.get('isVip')} isPurchased={m.get('isPurchased')}")
    db_price = mysql(f"select price from music where id={SONG};")
    ck("会员: 详情 price 是两位小数字符串且等于 music.price（3.50）",
       isinstance(m.get("price"), str) and m.get("price") == "3.50" and float(db_price) == 3.5,
       f"api={m.get('price')!r} db={db_price}")
    ck("会员: 详情 price 保留小数点（不是整型 3 / 3.0）",
       m.get("price") == "3.50", m.get("price"))

    d = get("getMusicDetail", {"musicId": SONG}, uid=NON_VIP_UID)
    m2 = d.get("data") or {}
    ck("非会员: localPlayUrl=null（B 方案）", m2.get("localPlayUrl") is None, m2.get("localPlayUrl"))
    ck("非会员: localPreviewUrl=试听地址", m2.get("localPreviewUrl") == PREVIEW, m2.get("localPreviewUrl"))
    ck("非会员: isPreview=true", m2.get("isPreview") is True, m2.get("isPreview"))
    ck("非会员: isVip=false 且 isPurchased=false",
       m2.get("isVip") is False and m2.get("isPurchased") is False,
       f"isVip={m2.get('isVip')} isPurchased={m2.get('isPurchased')}")
    ck("非会员: 详情不返回 playUrl", "playUrl" not in m2, sorted(m2.keys()))
    ck("会员: 详情不返回 playUrl", "playUrl" not in m, sorted(m.keys()))

    # 会员歌但试听地址为空：两地址都为空，前端应提示需要会员并禁用播放
    mysql(f"update music set local_preview_url=NULL where id={SONG};")
    d = get("getMusicDetail", {"musicId": SONG}, uid=NON_VIP_UID)
    m3 = d.get("data") or {}
    ck("非会员 + 无试听地址: localPlayUrl / localPreviewUrl 都为 null",
       m3.get("localPlayUrl") is None and m3.get("localPreviewUrl") is None,
       (m3.get("localPlayUrl"), m3.get("localPreviewUrl")))
    mysql(f"update music set local_preview_url='{PREVIEW}' where id={SONG};")

    # 免费歌：非会员也能拿完整地址
    mysql(f"update music set need_vip=0 where id={SONG};")
    d = get("getMusicDetail", {"musicId": SONG}, uid=NON_VIP_UID)
    ck("免费歌: 非会员拿完整地址", (d.get("data") or {}).get("localPlayUrl") == full, (d.get("data") or {}).get("localPlayUrl"))
    mysql(f"update music set need_vip=1 where id={SONG};")

    # 不存在的 id
    d = get("getMusicDetail", {"musicId": 999999999}, uid=VIP_UID)
    ck("不存在的歌曲: status=FAIL", d.get("status") == "FAIL" and d.get("msg"), d.get("msg"))

    print("5) 其它音乐接口也返回 duration")
    checks = [
        ("getKeywordMusic", {}, lambda r: (r.get("data") or {})),
        ("getMusicRecord", {"pageNum": 1, "pageSize": 3}, lambda r: (r.get("data") or [None])[0]),
        ("queryMusic", {"songName": kw, "pageNum": 1, "pageSize": 3}, lambda r: (r.get("data") or [None])[0]),
        ("getMusicListByAuthorId", {"authorId": "6051570", "pageNum": 1, "pageSize": 3}, lambda r: (r.get("data") or [None])[0]),
        ("getMusicLike", {"pageNum": 1, "pageSize": 3}, lambda r: (r.get("data") or [None])[0]),
        ("getMusicListByFavoriteId", {"favoriteId": 21, "pageNum": 1, "pageSize": 3}, lambda r: (r.get("data") or [None])[0]),
        ("getRecommendMusic", {"pageNum": 1, "pageSize": 3}, lambda r: (r.get("data") or [None])[0]),
    ]
    for path, params, pick in checks:
        try:
            r = get(path, params)
            obj = pick(r)
            ck(f"{path}: 首条含 duration", isinstance(obj, dict) and "duration" in obj,
               f"status={r.get('status')} keys={'有' if isinstance(obj, dict) else '无数据'}")
        except Exception as e:
            ck(f"{path}: 首条含 duration", False, str(e)[:60])
finally:
    mysql(f"update music set need_vip={need}, local_preview_url={'NULL' if prev == 'NULL' else chr(39)+prev+chr(39)}, price={orig_price} where id={SONG};")
    print("  还原:", mysql(f"select concat_ws('|', need_vip, ifnull(local_preview_url,'NULL')) from music where id={SONG};"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

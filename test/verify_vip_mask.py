#!/usr/bin/env python3
"""music 会员播放地址屏蔽（方案A）端到端验证。

跑法：cd fast-api-app-service && .venv/bin/python test/verify_vip_mask.py
会临时改 music id=2 的 need_vip/local_preview_url 并插 music_user_vip 行，跑完自动还原。

  1) 非会员 + need_vip=1 -> localPlayUrl 换成试听地址, isPreview=true, needVip=1
  2) 会员（expire_time 未来） -> localPlayUrl 是完整地址, 无 isPreview
  3) 会员（expire_time 已过期） -> 重新屏蔽
  4) 会员 is_forever=1（expire_time 过去） -> 仍算会员, 返回完整地址
  5) 非会员 + need_vip=0（免费歌） -> 原样返回完整地址
（脚本式回归校验，不是框架化测试套件）
"""
import hashlib
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv
from sqlalchemy import text

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
load_dotenv(dotenv_path=REPO / ".env")
from common.config.common_database import SessionLocal  # noqa: E402

BASE = "http://localhost:4000"
ACCOUNT, PASSWORD = "吴时吴刻", "123456"
PREVIEW = "/static/music/preview/hv-verify-preview.mp3"
TEST_SONG_ID = 2

bad = []


def ck(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' else ''}")
    if not ok:
        bad.append(label)


def login():
    r = requests.post(f"{BASE}/service/user/login",
                      json={"userAccount": ACCOUNT, "password": hashlib.md5(PASSWORD.encode()).hexdigest()},
                      timeout=15)
    d = r.json()
    return d.get("data") or {}, (d.get("token") or "")


def search(token, keyword):
    r = requests.get(f"{BASE}/service/music/searchMusic",
                     params={"keyword": keyword, "pageNum": 1, "pageSize": 20},
                     headers={"Authorization": f"Bearer {token}"}, timeout=30)
    return r.json()


def find(resp, music_id):
    data = resp.get("data") or []
    for m in data:
        if m.get("id") == music_id:
            return m
    return None


DETAIL_BASE = os.getenv("DETAIL_BASE_URL", "http://127.0.0.1:4002")


def detail(user_id, music_id=2):
    """播放地址只在详情接口下发（列表/搜索不返回 localPlayUrl / playUrl）。"""
    r = requests.get(f"{DETAIL_BASE}/service/music/getMusicDetail",
                     params={"musicId": music_id}, headers={"X-User-Id": user_id}, timeout=30)
    return (r.json() or {}).get("data") or {}


db = SessionLocal()
try:
    user, token = login()
    user_id = user.get("id")
    ck("登录拿到 token / userId", bool(token) and bool(user_id), f"userId={user_id}")

    song = db.execute(text("select id, song_name, author_name, duration, need_vip, local_play_url, local_preview_url from music where id=:i"),
                      {"i": TEST_SONG_ID}).mappings().first()
    kw = (song["song_name"] or "")[:6]
    orig = dict(song)
    ck("测试歌曲存在且有完整播放地址", bool(orig["local_play_url"]), f"id={TEST_SONG_ID} kw={kw}")

    # 快照该用户原来的会员记录（跑完还原，不能把真实数据删了）
    orig_vip = db.execute(text(
        "select vip_level, start_time, expire_time, is_forever, last_package_id, last_order_no "
        "from music_user_vip where user_id=:u"), {"u": user_id}).mappings().first()
    db.execute(text("delete from music_user_vip where user_id=:u"), {"u": user_id})
    db.commit()

    def set_song(need_vip, preview):
        db.execute(text("update music set need_vip=:n, local_preview_url=:p where id=:i"),
                   {"n": need_vip, "p": preview, "i": TEST_SONG_ID})
        db.commit()

    def set_vip(expire_delta_hours, is_forever=0):
        now = datetime.now()
        db.execute(text("delete from music_user_vip where user_id=:u"), {"u": user_id})
        db.execute(text("""insert into music_user_vip(user_id, vip_level, start_time, expire_time, is_forever, create_time, update_time)
                           values (:u, 1, :s, :e, :f, now(), now())"""),
                   {"u": user_id, "s": now - timedelta(days=10),
                    "e": now + timedelta(hours=expire_delta_hours), "f": is_forever})
        db.commit()

    # ---------- 1) 非会员 + 会员歌 ----------
    set_song(1, PREVIEW)
    m = find(search(token, kw), TEST_SONG_ID)
    ck("非会员: 列表能拿到该歌", m is not None)
    if m:
        ck("非会员: needVip=1 字段返回", m.get("needVip") == 1, m.get("needVip"))
        ck("非会员: localPlayUrl 为 null（B 方案）", m.get("localPlayUrl") is None, m.get("localPlayUrl"))
        ck("非会员: localPreviewUrl 为试听地址", m.get("localPreviewUrl") == PREVIEW, m.get("localPreviewUrl"))
        ck("非会员: 完整地址没有下发", orig["local_play_url"] not in str(m.get("localPlayUrl")))
        ck("非会员: isPreview=true", m.get("isPreview") is True, m.get("isPreview"))
        ck("duration 字段返回（默认 0 也可读）", "duration" in m, m.get("duration"))
        ck("localPreviewUrl 原值返回", m.get("localPreviewUrl") == PREVIEW)

    # 试听地址为空 -> localPlayUrl 应为 null（不能回退成完整地址）
    set_song(1, None)
    m = find(search(token, kw), TEST_SONG_ID)
    ck("非会员 + 试听地址为空: localPlayUrl=null（不回退完整地址）",
       m is not None and m.get("localPlayUrl") is None, None if m is None else m.get("localPlayUrl"))
    set_song(1, PREVIEW)

    # ---------- 2) 会员（未过期） ----------
    set_vip(+24)
    m = detail(user_id)
    ck("会员: localPlayUrl 是完整地址", m.get("localPlayUrl") == orig["local_play_url"], m.get("localPlayUrl"))
    ck("会员: 不带 isPreview", not m.get("isPreview"), m.get("isPreview"))
    ck("会员: needVip 仍如实返回", m.get("needVip") == 1)

    # ---------- 3) 会员但已过期 ----------
    set_vip(-24)
    m = detail(user_id)
    ck("会员已过期: localPlayUrl 又是 null", m.get("localPlayUrl") is None, m.get("localPlayUrl"))

    # ---------- 4) 永久会员（expire_time 在过去也算会员） ----------
    set_vip(-24, is_forever=1)
    m = detail(user_id)
    ck("永久会员(is_forever=1): 返回完整地址", m.get("localPlayUrl") == orig["local_play_url"], m.get("localPlayUrl"))

    # ---------- 5) 免费歌不受影响 ----------
    db.execute(text("delete from music_user_vip where user_id=:u"), {"u": user_id})
    db.commit()
    set_song(0, None)
    m = detail(user_id)
    ck("非会员 + need_vip=0（免费歌）: 原样返回完整地址", m.get("localPlayUrl") == orig["local_play_url"], m.get("localPlayUrl"))
    ck("免费歌: needVip=0", m.get("needVip") == 0)
finally:
    # ---------- 还原 ----------
    try:
        db.execute(text("update music set need_vip=:n, local_preview_url=:p where id=:i"),
                   {"n": orig["need_vip"], "p": orig["local_preview_url"], "i": TEST_SONG_ID})
        db.execute(text("delete from music_user_vip where user_id=:u"), {"u": user_id})
        if orig_vip is not None:
            db.execute(text(
                "insert into music_user_vip(user_id, vip_level, start_time, expire_time, is_forever, "
                "last_package_id, last_order_no, create_time, update_time) "
                "values (:u, :lvl, :st, :et, :fv, :pkg, :ord, now(), now())"),
                {"u": user_id, "lvl": orig_vip["vip_level"], "st": orig_vip["start_time"],
                 "et": orig_vip["expire_time"], "fv": orig_vip["is_forever"],
                 "pkg": orig_vip["last_package_id"], "ord": orig_vip["last_order_no"]})
        db.commit()
        now = db.execute(text("select need_vip, local_preview_url from music where id=:i"), {"i": TEST_SONG_ID}).mappings().first()
        left = db.execute(text("select count(*) from music_user_vip")).scalar()
        print(f"  还原: music id={TEST_SONG_ID} need_vip={now['need_vip']} preview={now['local_preview_url']} | music_user_vip 行数={left}")
    except Exception as e:
        print("  还原失败:", e)
    db.close()

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

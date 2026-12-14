#!/usr/bin/env python3
"""getUserVipInfo（用户最近一次会员情况）回归校验。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_user_vip_info.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_user_vip_info.py   # Spring（先启动 music 3002）

覆盖：有效会员 / 已过期 / 永久会员 / 从未开通（无记录）4 种返回结构。
会临时改写 f71d6c016fa94cd29f9db53f71ec7b62 的 music_user_vip 行，跑完还原成原值（有效会员：expire=2027-01-13）。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import subprocess
import sys

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")
VIP_UID = "f71d6c016fa94cd29f9db53f71ec7b62"
NO_VIP_UID = "hv-verify-no-vip-user"

bad = []


def ck(label: str, ok: bool, detail: object = ""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' and detail is not None else ''}")
    if not ok:
        bad.append(label)


def mysql(sql):
    return subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
                          capture_output=True, text=True).stdout.strip()


def api(uid):
    r = requests.get(f"{BASE}/service/music/getUserVipInfo", headers={"X-User-Id": uid}, timeout=20)
    return r.json()


orig = mysql(f"select concat_ws('|', ifnull(start_time,'NULL'), expire_time, is_forever, ifnull(last_package_id,'NULL'), ifnull(last_order_no,'NULL')) "
             f"from music_user_vip where user_id='{VIP_UID}';")
orig_start, orig_expire, orig_forever, orig_pkg, orig_order = orig.split("|")
print(f"基线: start={orig_start} expire={orig_expire} is_forever={orig_forever} package={orig_pkg}")

try:
    print(f"1) 有效会员（BASE={BASE}）")
    r = api(VIP_UID)
    d = r.get("data") or {}
    ck("status=SUCCESS", r.get("status") == "SUCCESS")
    ck("isVip=true", d.get("isVip") is True, d.get("isVip"))
    ck("isExpired=false", d.get("isExpired") is False, d.get("isExpired"))
    # FastAPI 时间序列化为 ISO（2027-01-13T22:19:58），Spring 为 yyyy-MM-dd HH:mm:ss —— 统一成同一格式比较
    ck("expireTime = " + orig_expire,
       str(d.get("expireTime", "")).replace("T", " ") == orig_expire, d.get("expireTime"))
    ck("packageName=月度套餐", d.get("packageName") == "月度套餐", d.get("packageName"))
    ck("packageId=1", d.get("packageId") == 1, d.get("packageId"))
    ck("lastOrderNo 非空", bool(d.get("lastOrderNo")), d.get("lastOrderNo"))
    ck("isForever=0", d.get("isForever") == 0, d.get("isForever"))
    ck("不返回过期天数（前端算）", "expireDays" not in d and "expiredDays" not in d and "remainDays" not in d)

    print("2) 已过期（临时把 expire_time 改成 10 天前）")
    mysql(f"update music_user_vip set expire_time = date_sub(now(), interval 10 day) where user_id='{VIP_UID}';")
    r = api(VIP_UID)
    d = r.get("data") or {}
    ck("isVip=false", d.get("isVip") is False, d.get("isVip"))
    ck("isExpired=true", d.get("isExpired") is True, d.get("isExpired"))
    ck("expireTime 仍在（过去的时间）", bool(d.get("expireTime")), d.get("expireTime"))
    ck("套餐信息仍返回", d.get("packageName") == "月度套餐" and d.get("packageId") == 1)

    print("3) 永久会员（is_forever=1）")
    mysql(f"update music_user_vip set is_forever=1 where user_id='{VIP_UID}';")
    r = api(VIP_UID)
    d = r.get("data") or {}
    ck("isVip=true", d.get("isVip") is True, d.get("isVip"))
    ck("isForever=1", d.get("isForever") == 1, d.get("isForever"))
    ck("isExpired=false", d.get("isExpired") is False, d.get("isExpired"))

    print("4) 从未开通（无 music_user_vip 记录）")
    r = api(NO_VIP_UID)
    d = r.get("data") or {}
    ck("status=SUCCESS", r.get("status") == "SUCCESS")
    ck("isVip=false", d.get("isVip") is False, d.get("isVip"))
    ck("isExpired=false", d.get("isExpired") is False, d.get("isExpired"))
    ck("expireTime=null", d.get("expireTime") is None, d.get("expireTime"))
    ck("packageName=null", d.get("packageName") is None, d.get("packageName"))
    ck("返回字段齐全", set(d.keys()) >= {"isVip", "isExpired", "isForever", "vipLevel", "startTime",
                                        "expireTime", "packageId", "packageName", "lastOrderNo"}, sorted(d.keys()))
finally:
    mysql(f"update music_user_vip set start_time='{orig_start}', expire_time='{orig_expire}', is_forever={orig_forever} "
          f"where user_id='{VIP_UID}';")
    print("  还原:", mysql(f"select concat_ws('|', start_time, expire_time, is_forever) from music_user_vip where user_id='{VIP_UID}';"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

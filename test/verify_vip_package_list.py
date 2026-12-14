#!/usr/bin/env python3
"""getVipPackageList（会员套餐列表）回归校验。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4002 .venv/bin/python test/verify_vip_package_list.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3002 .venv/bin/python test/verify_vip_package_list.py   # Spring（先启动 music 3002）

覆盖：3 条套餐、按 sort 排序、字段齐全、benefit 解析成数组、下架（status=0）不返回（跑完还原）。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import subprocess
import sys

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4002")

bad = []


def ck(label: str, ok: bool, detail: object = ""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' and detail is not None else ''}")
    if not ok:
        bad.append(label)


def mysql(sql):
    return subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
                          capture_output=True, text=True).stdout.strip()


def api():
    r = requests.get(f"{BASE}/service/music/getVipPackageList", timeout=20)
    return r.json()


orig_status = mysql("select status from music_vip_package where name='季度套餐';")

try:
    print(f"1) 套餐列表（BASE={BASE}）")
    r = api()
    ck("status=SUCCESS", r.get("status") == "SUCCESS", r.get("status"))
    data = r.get("data") or []
    ck("返回 3 条套餐", len(data) == 3, [p.get("name") for p in data])
    ck("total=3", r.get("total") == 3, r.get("total"))
    ck("按 sort 排序（月度/季度/年度）",
       [p.get("name") for p in data] == ["月度套餐", "季度套餐", "年度套餐"], [p.get("name") for p in data])

    first = data[0] if data else {}
    need_fields = {"id", "name", "packageType", "price", "originalPrice", "durationDays",
                   "description", "benefit", "isRecommend", "sort", "status"}
    ck("字段齐全", need_fields <= set(first.keys()), sorted(need_fields - set(first.keys())))
    ck("月度套餐 price=15 / originalPrice=18 / durationDays=30",
       float(first.get("price", 0)) == 15.0 and float(first.get("originalPrice", 0)) == 18.0 and first.get("durationDays") == 30,
       f"{first.get('price')} / {first.get('originalPrice')} / {first.get('durationDays')}")
    ck("benefit 是数组", isinstance(first.get("benefit"), list), first.get("benefit"))
    ck("季度套餐 isRecommend=1", next((p.get("isRecommend") for p in data if p.get("name") == "季度套餐"), None) == 1)
    ck("年度套餐 durationDays=365",
       next((p.get("durationDays") for p in data if p.get("name") == "年度套餐"), None) == 365)

    print("2) 下架的套餐不返回（临时把 季度套餐 置为下架）")
    mysql("update music_vip_package set status=0 where name='季度套餐';")
    r = api()
    names = [p.get("name") for p in (r.get("data") or [])]
    ck("只剩 2 条（季度套餐被过滤）", len(names) == 2 and "季度套餐" not in names, names)
    ck("total=2", r.get("total") == 2, r.get("total"))
finally:
    mysql(f"update music_vip_package set status={orig_status} where name='季度套餐';")
    print("  还原: 季度套餐 status =", mysql("select status from music_vip_package where name='季度套餐';"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

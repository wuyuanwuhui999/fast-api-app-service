#!/usr/bin/env python3
"""会员下单/支付（mock）与续费叠加 回归校验。

跑法：
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:4012 .venv/bin/python test/verify_vip_order.py   # FastAPI
    cd fast-api-app-service && BASE_URL=http://127.0.0.1:3012 .venv/bin/python test/verify_vip_order.py   # Spring（先启动 pay 3012）

覆盖：
  1) 未过期会员（剩 N 天）再买月度 30 天 -> expire 在原到期时间上 +30 天（10+30 场景）
  2) 已过期会员再买 -> expire = now + 30（不是旧 expire + 30）
  3) 从未开通用户再买 -> 新增 user_vip，start_time=now，expire=now+30
  4) 重复支付幂等：再调一次 payVipOrder，expire 不变，msg 提示已支付
  5) 下单只建待支付订单，不改会员；非法套餐 / 不存在的订单 返回 FAIL
  6) getUserVipInfo 反映续费后的 expireTime
会临时插入测试用户与订单，跑完清理，并把 VIP 用户的 expire_time 还原。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import subprocess
import sys
from datetime import datetime, timedelta

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:4012")
VIP_UID = "f71d6c016fa94cd29f9db53f71ec7b62"
NEW_UID = "hv-verify-vip-new-user"
EXPIRED_UID = "hv-verify-vip-expired-user"

bad = []


def ck(label: str, ok: bool, detail: object = ""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' and detail is not None else ''}")
    if not ok:
        bad.append(label)


def mysql(sql):
    return subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
                          capture_output=True, text=True).stdout.strip()


def post(path, params, uid):
    r = requests.post(f"{BASE}/service/pay/{path}", params=params, headers={"X-User-Id": uid}, timeout=20)
    return r.json()


def get(path, params, uid):
    r = requests.get(f"{BASE}/service/pay/{path}", params=params, headers={"X-User-Id": uid}, timeout=20)
    return r.json()


def dt(s):
    """统一解析两种时间格式（FastAPI: T 分隔 / Spring: 空格分隔）"""
    return datetime.strptime(str(s).replace("T", " ")[:19], "%Y-%m-%d %H:%M:%S")


orig_expire = mysql(f"select expire_time from user_vip where user_id='{VIP_UID}';")
orig_start = mysql(f"select start_time from user_vip where user_id='{VIP_UID}';")
orig_pkg = mysql(f"select ifnull(last_package_id,'NULL') from user_vip where user_id='{VIP_UID}';")
orig_order = mysql(f"select ifnull(last_order_no,'NULL') from user_vip where user_id='{VIP_UID}';")
created_orders = []

try:
    # 清理测试残留
    mysql(f"delete from vip_order where user_id in ('{NEW_UID}','{EXPIRED_UID}') or user_id='{VIP_UID}' and create_time >= date_sub(now(), interval 5 minute);")
    mysql(f"delete from user_vip where user_id in ('{NEW_UID}','{EXPIRED_UID}');")

    print(f"1) 未过期会员（BASE={BASE}）：买月度套餐 30 天 -> 在原到期时间上累加")
    r = post("createVipOrder", {"packageId": 1}, VIP_UID)
    d = r.get("data") or {}
    ck("下单成功 status=SUCCESS", r.get("status") == "SUCCESS", f"{r.get('status')} msg={r.get('msg')}")
    order_no = d.get("orderNo")
    ck("订单 payStatus=0（待支付）", d.get("payStatus") == 0, d.get("payStatus"))
    ck("订单快照：月度套餐 / 15.00 / 30 天",
       d.get("packageName") == "月度套餐" and float(d.get("price", 0)) == 15.0 and d.get("durationDays") == 30,
       f"{d.get('packageName')} {d.get('price')} {d.get('durationDays')}")
    ck("下单不改会员 expireTime", mysql(f"select expire_time from user_vip where user_id='{VIP_UID}';") == orig_expire)
    created_orders.append(order_no)

    r = post("payVipOrder", {"orderNo": order_no}, VIP_UID)
    d = r.get("data") or {}
    ck("支付成功 status=SUCCESS", r.get("status") == "SUCCESS", f"{r.get('status')} msg={r.get('msg')}")
    ck("订单 payStatus=1 / payType=mock", d.get("payStatus") == 1 and d.get("payType") == "mock",
       f"{d.get('payStatus')} {d.get('payType')}")
    ck("expireTime = 原 expire + 30 天（10+30 场景）",
       dt(d.get("expireTime")) == dt(orig_expire) + timedelta(days=30),
       f"{d.get('expireTime')} (原 {orig_expire})")
    ck("startTime 不变（续费不重置）", dt(d.get("startTime")) == dt(orig_start), f"{d.get('startTime')} (原 {orig_start})")
    ck("vip_start_time = 原 expire（这单从原到期时间开始生效）",
       dt(d.get("vipStartTime")) == dt(orig_expire), d.get("vipStartTime"))
    ck("vipExpireTime = 新 expire", dt(d.get("vipExpireTime")) == dt(d.get("expireTime")), d.get("vipExpireTime"))
    ck("lastOrderNo 更新为这单", d.get("lastOrderNo") == order_no, d.get("lastOrderNo"))

    r = get("getUserVipInfo", {}, VIP_UID)
    info = r.get("data") or {}
    ck("getUserVipInfo 体现续费后的 expireTime",
       dt(info.get("expireTime")) == dt(orig_expire) + timedelta(days=30), info.get("expireTime"))
    ck("getUserVipInfo isVip=true / isExpired=false", info.get("isVip") is True and info.get("isExpired") is False)

    print("2) 重复支付幂等：再调一次 payVipOrder")
    r = post("payVipOrder", {"orderNo": order_no}, VIP_UID)
    d2 = r.get("data") or {}
    ck("返回已支付提示", "已支付" in (r.get("msg") or ""), r.get("msg"))
    ck("expireTime 没有再叠加", dt(d2.get("expireTime")) == dt(orig_expire) + timedelta(days=30), d2.get("expireTime"))
    ck("库里 expire_time 也没有再叠加",
       dt(mysql(f"select expire_time from user_vip where user_id='{VIP_UID}';")) == dt(orig_expire) + timedelta(days=30))

    print("3) 已过期会员再买：expire = now + 30（不是旧 expire + 30）")
    expired_at = datetime.now() - timedelta(days=5)
    mysql(f"insert into user_vip(user_id, vip_level, start_time, expire_time, is_forever, create_time, update_time) "
          f"values('{EXPIRED_UID}', 1, '{expired_at - timedelta(days=30):%Y-%m-%d %H:%M:%S}', '{expired_at:%Y-%m-%d %H:%M:%S}', 0, now(), now());")
    r = post("createVipOrder", {"packageId": 1}, EXPIRED_UID)
    o2 = (r.get("data") or {}).get("orderNo")
    created_orders.append(o2)
    r = post("payVipOrder", {"orderNo": o2}, EXPIRED_UID)
    d = r.get("data") or {}
    new_exp = dt(d.get("expireTime"))
    now = datetime.now()
    ck("expire = now + 30 天", abs((new_exp - (now + timedelta(days=30))).total_seconds()) < 120,
       f"{d.get('expireTime')}")
    ck("没有把过期的 5 天算进去（不是 now+25）", (new_exp - now).days >= 29, (new_exp - now).days)
    ck("isVip=true", d.get("isVip") is True)

    print("4) 从未开通用户购买：新增会员记录")
    r = post("createVipOrder", {"packageId": 2}, NEW_UID)   # 季度套餐 90 天
    o3 = (r.get("data") or {}).get("orderNo")
    created_orders.append(o3)
    r = post("payVipOrder", {"orderNo": o3}, NEW_UID)
    d = r.get("data") or {}
    ck("付款成功且成为会员", d.get("isVip") is True and d.get("isExpired") is False,
       f"isVip={d.get('isVip')} msg={r.get('msg')}")
    ck("季度套餐 90 天", abs((dt(d.get("expireTime")) - datetime.now()).days - 89) <= 1,
       f"{(dt(d.get('expireTime')) - datetime.now()).days} 天")
    ck("startTime 有值（首次开通）", d.get("startTime") is not None, d.get("startTime"))
    cnt = mysql(f"select count(*) from user_vip where user_id='{NEW_UID}';")
    ck("user_vip 新增 1 条", cnt == "1", cnt)

    print("5) 异常分支")
    r = post("createVipOrder", {"packageId": 999999}, NEW_UID)
    ck("不存在的套餐 -> FAIL", r.get("status") == "FAIL", r.get("msg"))
    r = post("payVipOrder", {"orderNo": "VIP-NOT-EXIST"}, NEW_UID)
    ck("不存在的订单 -> FAIL", r.get("status") == "FAIL", r.get("msg"))
    r = post("payVipOrder", {"orderNo": o3}, VIP_UID)
    ck("别人的订单 -> FAIL（不能替他人支付）", r.get("status") == "FAIL", r.get("msg"))

    print("6) 待支付会员订单查询 getPendingVipOrder + 取消 cancelVipOrder")
    expire_before = mysql(f"select expire_time from user_vip where user_id='{NEW_UID}';")
    r = get("getPendingVipOrder", {}, NEW_UID)
    d = r.get("data") or {}
    ck("没有待支付订单：hasPendingOrder=false 且订单字段为 null",
       r.get("status") == "SUCCESS" and d.get("hasPendingOrder") is False and d.get("orderNo") is None
       and d.get("payStatus") is None, d)
    r = post("createVipOrder", {"packageId": 1}, NEW_UID)
    o4 = (r.get("data") or {}).get("orderNo")
    created_orders.append(o4)
    r = get("getPendingVipOrder", {}, NEW_UID)
    d = r.get("data") or {}
    ck("下单后 getPendingVipOrder：hasPendingOrder=true + 订单快照（月度/15.0/30 天/待支付/下单时间）",
       r.get("status") == "SUCCESS" and d.get("hasPendingOrder") is True and d.get("orderNo") == o4
       and d.get("payStatus") == 0 and d.get("packageName") == "月度套餐"
       and abs(float(d.get("price") or 0) - 15.0) < 0.001 and d.get("durationDays") == 30
       and d.get("createTime"), d)
    r = post("cancelVipOrder", {"orderNo": o4}, NEW_UID)
    d = r.get("data") or {}
    ck("取消待支付订单：SUCCESS + payStatus=2 + msg 订单已取消",
       r.get("status") == "SUCCESS" and d.get("payStatus") == 2 and "已取消" in (r.get("msg") or ""),
       f"{r.get('msg')} payStatus={d.get('payStatus')}")
    r = get("getPendingVipOrder", {}, NEW_UID)
    ck("取消后 getPendingVipOrder：hasPendingOrder=false",
       r.get("status") == "SUCCESS" and (r.get("data") or {}).get("hasPendingOrder") is False, r.get("data"))
    ck("取消订单不改 user_vip（expire 不变）",
       mysql(f"select expire_time from user_vip where user_id='{NEW_UID}';") == expire_before)
    r = post("cancelVipOrder", {"orderNo": o4}, NEW_UID)
    ck("重复取消幂等：SUCCESS + msg 订单已取消",
       r.get("status") == "SUCCESS" and "已取消" in (r.get("msg") or ""), r.get("msg"))
    r = post("payVipOrder", {"orderNo": o4}, NEW_UID)
    ck("已取消订单不能支付（订单状态不可支付）",
       r.get("status") == "FAIL" and "不可支付" in (r.get("msg") or ""), r.get("msg"))
    r = post("cancelVipOrder", {"orderNo": o3}, NEW_UID)
    ck("已支付订单不能取消（订单已支付，无法取消）",
       r.get("status") == "FAIL" and "已支付" in (r.get("msg") or ""), r.get("msg"))
    r = post("cancelVipOrder", {"orderNo": "VIP-NOT-EXIST"}, NEW_UID)
    ck("不存在的订单取消被拦（订单不存在）",
       r.get("status") == "FAIL" and "订单不存在" in (r.get("msg") or ""), r.get("msg"))
    r = post("createVipOrder", {"packageId": 1}, VIP_UID)
    o5 = (r.get("data") or {}).get("orderNo")
    created_orders.append(o5)
    r = post("cancelVipOrder", {"orderNo": o5}, NEW_UID)
    ck("别人的待支付订单不能取消（订单不存在）",
       r.get("status") == "FAIL" and "订单不存在" in (r.get("msg") or ""), r.get("msg"))
    ck("取消别人订单失败后它仍是待支付",
       mysql(f"select pay_status from vip_order where order_no='{o5}';") == "0")
finally:
    for o in created_orders:
        if o:
            mysql(f"delete from vip_order where order_no='{o}';")
    mysql(f"delete from user_vip where user_id in ('{NEW_UID}','{EXPIRED_UID}');")
    mysql(f"update user_vip set expire_time='{orig_expire}', start_time='{orig_start}', "
          f"is_forever=0, last_package_id={orig_pkg if orig_pkg != 'NULL' else 'NULL'}, "
          f"last_order_no={repr(orig_order) if orig_order != 'NULL' else 'NULL'} where user_id='{VIP_UID}';")
    print("  还原:", mysql(f"select user_id, expire_time from user_vip;").replace("\n", " | "))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

#!/usr/bin/env python3
"""单曲购买回归校验（pay 模块 7 个接口 + music 模块播放权限）：FastAPI / Spring 两端通用。

用法：
    python test/verify_music_purchase.py                       # 默认 FastAPI：pay 4012 / music 4002
    PAY_URL=http://127.0.0.1:3012 MUSIC_URL=http://127.0.0.1:3002 python test/verify_music_purchase.py   # Spring

覆盖：
    1) getMusicSaleInfo：付费歌 canBuy=true、免费歌 canBuy=false
    2) createMusicOrder 拦截：免费歌 / 已购 / 待支付订单重复下单 / 有效会员（拦截提示文案）
    3) createMusicOrder -> 待支付订单；getMusicOrderList（含 payStatus 过滤）
    4) 播放权限：非会员未购买 -> getMusicDetail 的 localPlayUrl=null 且 isPreview=true
    5) payMusicOrder -> 已支付 + 写入 user_music_purchase；重复支付幂等
    6) isMusicPurchased / getMusicPurchaseList / getMusicDetail 已购后可播完整版
    7) cancelMusicOrder（待支付可取消、已取消幂等、已取消不可支付、取消后可重新下单）
清理：跑完删除 hv-verify% 的测试订单 / 权益，恢复被临时改价的 music 行。
"""
import os
import subprocess
import sys

import requests

PAY_URL = os.getenv("PAY_URL", "http://127.0.0.1:4012").rstrip("/")
MUSIC_URL = os.getenv("MUSIC_URL", "http://127.0.0.1:4002").rstrip("/")
UID = os.getenv("TEST_USER_ID", "hv-verify-mp-user")
VIP_UID = os.getenv("VIP_USER_ID", "f71d6c016fa94cd29f9db53f71ec7b62")
MYSQL = ["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e"]

bad = []


def ck(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' else ''}")
    if not ok:
        bad.append(label)


def sql(statement):
    r = subprocess.run(MYSQL + [statement], capture_output=True, text=True)
    if r.returncode != 0:
        print("  [SQL 失败]", statement[:120], r.stderr.strip()[-200:])
    return r.stdout.strip()


def call(method, base, path, params=None, user_id=UID):
    url = base + path
    headers = {"X-User-Id": user_id} if user_id else {}
    try:
        r = requests.request(method, url, params=params or {}, headers=headers, timeout=20)
        body = r.json()
        return body if isinstance(body, dict) else {"data": body}
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)}


def main():
    print(f"== 单曲购买校验：PAY_URL={PAY_URL} MUSIC_URL={MUSIC_URL} 测试用户={UID}")
    # ---------- 准备：挑 3 首歌（付费歌A、付费歌B、免费歌），临时设 need_vip / price（跑完按快照还原） ----------
    paid_a = int(sql("select id from music where local_play_url is not null and local_play_url <> '' order by id limit 1"))
    paid_b = int(sql(f"select id from music where local_play_url is not null and local_play_url <> '' and id <> {paid_a} order by id limit 1"))
    free_id = int(sql(f"select id from music where local_play_url is not null and local_play_url <> '' and id not in ({paid_a},{paid_b}) order by id limit 1"))
    snapshot = sql(f"select id, need_vip, price from music where id in ({paid_a},{paid_b},{free_id}) order by id")
    snap_rows = {int(line.split("\t")[0]): line.split("\t")[1:] for line in snapshot.splitlines() if line.strip()}
    print(f"  测试歌曲：付费A={paid_a} 付费B={paid_b} 免费={free_id}（快照 {snapshot.replace(chr(10), ' | ')}）")

    def cleanup():
        sql(f"delete from music_order where user_id like 'hv-verify%'")
        sql(f"delete from user_music_purchase where user_id like 'hv-verify%'")
        # 恢复 music 行原始 need_vip / price
        for mid, (nv, pr) in snap_rows.items():
            sql(f"update music set need_vip={nv}, price={pr} where id={mid}")

    try:
        cleanup()
        sql(f"update music set need_vip=1, price=3.00 where id={paid_a}")
        sql(f"update music set need_vip=1, price=2.50 where id={paid_b}")
        sql(f"update music set need_vip=0, price=0.00 where id={free_id}")

        print("1) getMusicSaleInfo")
        res = call("GET", PAY_URL, "/service/pay/getMusicSaleInfo", {"musicId": paid_a}, user_id=None)
        d = res.get("data") or {}
        ck("付费歌 canBuy=true 且价格=3.0", res.get("status") == "SUCCESS" and d.get("canBuy") is True
           and abs(float(d.get("price") or 0) - 3.0) < 0.001 and d.get("needVip") == 1, d)
        res = call("GET", PAY_URL, "/service/pay/getMusicSaleInfo", {"musicId": free_id}, user_id=None)
        d = res.get("data") or {}
        ck("免费歌 canBuy=false / needVip=0", res.get("status") == "SUCCESS" and d.get("canBuy") is False and d.get("needVip") == 0, d)

        print("2) 下单拦截：免费歌 / 有效会员")
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": free_id})
        ck("免费歌不能下单（提示无需购买）", res.get("status") == "FAIL" and "免费歌曲" in (res.get("msg") or ""), res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": paid_a}, user_id=VIP_UID)
        ck("有效会员不能下单（提示您已是会员…无需购买）",
           res.get("status") == "FAIL" and "您已是会员，可直接播放完整版，无需购买" in (res.get("msg") or ""), res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": 999999999})
        ck("歌曲不存在被拦", res.get("status") == "FAIL" and "歌曲不存在" in (res.get("msg") or ""), res.get("msg"))

        print("3) 待支付订单查询 / 创建订单 / 订单列表 / 待支付重复下单拦截")
        res = call("GET", PAY_URL, "/service/pay/getPendingMusicOrder", {"musicId": paid_a})
        d = res.get("data") or {}
        ck("下单前 getPendingMusicOrder：hasPendingOrder=false 且订单字段为 null",
           res.get("status") == "SUCCESS" and d.get("hasPendingOrder") is False and d.get("orderNo") is None
           and d.get("musicId") == paid_a and d.get("isPurchased") is False, d)
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": paid_a})
        d = res.get("data") or {}
        order_a = d.get("orderNo")
        ck("非会员下单成功：待支付 + 金额快照 3.0 + 订单号 MO 开头",
           res.get("status") == "SUCCESS" and d.get("payStatus") == 0 and abs(float(d.get("price") or 0) - 3.0) < 0.001
           and str(order_a or "").startswith("MO") and d.get("isPurchased") is False, d)
        res = call("GET", PAY_URL, "/service/pay/getPendingMusicOrder", {"musicId": paid_a})
        d = res.get("data") or {}
        ck("下单后 getPendingMusicOrder：hasPendingOrder=true + 订单号/金额/待支付",
           res.get("status") == "SUCCESS" and d.get("hasPendingOrder") is True and d.get("orderNo") == order_a
           and d.get("payStatus") == 0 and abs(float(d.get("price") or 0) - 3.0) < 0.001
           and d.get("musicId") == paid_a and d.get("songName") and d.get("createTime"), d)
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": paid_a})
        ck("同歌已有待支付订单被拦（提示您有未支付订单）",
           res.get("status") == "FAIL" and "您有未支付订单" in (res.get("msg") or ""), res.get("msg"))
        d = res.get("data") or {}
        ck("拦截时 data 里带这笔待支付订单（hasPendingOrder=true / orderNo 一致）",
           d.get("hasPendingOrder") is True and d.get("orderNo") == order_a, d)
        res = call("GET", PAY_URL, "/service/pay/getMusicOrderList", {"pageNum": 1, "pageSize": 10, "payStatus": 0})
        orders = res.get("data") or []
        ck("订单列表：待支付过滤能查到这笔订单",
           res.get("status") == "SUCCESS" and int(res.get("total") or 0) >= 1
           and any(o.get("orderNo") == order_a for o in orders), f"total={res.get('total')}")
        ck("订单列表：isPurchased=false", all(o.get("isPurchased") is False for o in orders if o.get("orderNo") == order_a))

        print("4) 播放权限：未购买的非会员只能试听；详情返回 isVip / isPurchased 标识")
        res = call("GET", MUSIC_URL, "/service/music/getMusicDetail", {"musicId": paid_a})
        d = res.get("data") or {}
        ck("未购买：localPlayUrl=null 且 isPreview=true",
           res.get("status") == "SUCCESS" and d.get("localPlayUrl") in (None, "") and d.get("isPreview") is True, d.get("isPreview"))
        ck("未购买非会员：isVip=false 且 isPurchased=false",
           d.get("isVip") is False and d.get("isPurchased") is False, f"isVip={d.get('isVip')} isPurchased={d.get('isPurchased')}")
        res = call("GET", MUSIC_URL, "/service/music/getMusicDetail", {"musicId": paid_a}, user_id=VIP_UID)
        dv = res.get("data") or {}
        ck("有效会员（未购买）：isVip=true、isPurchased=false、完整地址",
           dv.get("isVip") is True and dv.get("isPurchased") is False and bool(dv.get("localPlayUrl"))
           and not dv.get("isPreview"),
           f"isVip={dv.get('isVip')} isPurchased={dv.get('isPurchased')}")
        res = call("GET", PAY_URL, "/service/pay/isMusicPurchased", {"musicId": paid_a})
        ck("isMusicPurchased=false", res.get("status") == "SUCCESS" and (res.get("data") or {}).get("isPurchased") is False, res.get("data"))

        print("5) 支付订单（幂等）")
        res = call("POST", PAY_URL, "/service/pay/payMusicOrder", {"orderNo": order_a})
        d = res.get("data") or {}
        ck("支付成功：payStatus=1 + isPurchased=true + payType=mock",
           res.get("status") == "SUCCESS" and d.get("payStatus") == 1 and d.get("isPurchased") is True
           and d.get("payType") == "mock" and "支付成功" in (res.get("msg") or ""), res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/payMusicOrder", {"orderNo": order_a})
        ck("重复支付幂等：仍 SUCCESS 且 payStatus=1",
           res.get("status") == "SUCCESS" and (res.get("data") or {}).get("payStatus") == 1
           and "已支付" in (res.get("msg") or ""), res.get("msg"))
        ck("user_music_purchase 只有 1 条权益", sql(f"select count(*) from user_music_purchase where user_id='{UID}' and music_id={paid_a}") == "1")
        res = call("GET", PAY_URL, "/service/pay/getPendingMusicOrder", {"musicId": paid_a})
        d = res.get("data") or {}
        ck("支付后 getPendingMusicOrder：没有待支付订单（hasPendingOrder=false）",
           res.get("status") == "SUCCESS" and d.get("hasPendingOrder") is False and d.get("orderNo") is None, d)

        print("6) 已购：isMusicPurchased / getMusicPurchaseList / 已购后能拿完整播放地址 / 不能重复购买")
        res = call("GET", PAY_URL, "/service/pay/isMusicPurchased", {"musicId": paid_a})
        d = res.get("data") or {}
        ck("isMusicPurchased=true 且带订单号", d.get("isPurchased") is True and d.get("orderNo") == order_a, d)
        res = call("GET", PAY_URL, "/service/pay/getMusicPurchaseList", {"pageNum": 1, "pageSize": 10})
        rows = res.get("data") or []
        hit = next((x for x in rows if x.get("musicId") == paid_a), None)
        ck("已购列表含这首歌（songName/price/orderNo/payTime 齐全）",
           res.get("status") == "SUCCESS" and int(res.get("total") or 0) >= 1 and hit is not None
           and hit.get("orderNo") == order_a and hit.get("songName") and hit.get("price") is not None and hit.get("payTime"), hit)
        res = call("GET", MUSIC_URL, "/service/music/getMusicDetail", {"musicId": paid_a})
        d = res.get("data") or {}
        ck("已购：getMusicDetail 能拿到 localPlayUrl 完整地址且不再 isPreview",
           res.get("status") == "SUCCESS" and bool(d.get("localPlayUrl")) and not d.get("isPreview"), d.get("localPlayUrl"))
        ck("已购非会员：isVip=false 但 isPurchased=true（永久有效）",
           d.get("isVip") is False and d.get("isPurchased") is True,
           f"isVip={d.get('isVip')} isPurchased={d.get('isPurchased')}")
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": paid_a})
        ck("已购后不能再下单（提示您已购买过该单曲）",
           res.get("status") == "FAIL" and "您已购买过该单曲" in (res.get("msg") or ""), res.get("msg"))

        print("7) 取消订单流程（付费歌B）")
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": paid_b})
        order_b = (res.get("data") or {}).get("orderNo")
        ck("第二首歌下单成功", res.get("status") == "SUCCESS" and str(order_b or "").startswith("MO"), res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/cancelMusicOrder", {"orderNo": order_b})
        ck("取消待支付订单成功（payStatus=2）",
           res.get("status") == "SUCCESS" and (res.get("data") or {}).get("payStatus") == 2, res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/cancelMusicOrder", {"orderNo": order_b})
        ck("重复取消幂等（SUCCESS 且 msg 订单已取消）",
           res.get("status") == "SUCCESS" and "已取消" in (res.get("msg") or ""), res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/payMusicOrder", {"orderNo": order_b})
        ck("已取消订单不能支付", res.get("status") == "FAIL" and "不可支付" in (res.get("msg") or ""), res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/cancelMusicOrder", {"orderNo": "MO_NOT_EXIST"})
        ck("不存在的订单取消被拦（订单不存在）", res.get("status") == "FAIL" and "订单不存在" in (res.get("msg") or ""), res.get("msg"))
        res = call("GET", PAY_URL, "/service/pay/getPendingMusicOrder", {"musicId": paid_b})
        ck("取消后 getPendingMusicOrder：hasPendingOrder=false",
           res.get("status") == "SUCCESS" and (res.get("data") or {}).get("hasPendingOrder") is False, res.get("data"))
        res = call("POST", PAY_URL, "/service/pay/createMusicOrder", {"musicId": paid_b})
        order_b2 = (res.get("data") or {}).get("orderNo")
        ck("取消后可以重新下单", res.get("status") == "SUCCESS" and bool(order_b2) and order_b2 != order_b, res.get("msg"))
        res = call("POST", PAY_URL, "/service/pay/cancelMusicOrder", {"orderNo": order_a})
        ck("已支付订单不能取消（订单已支付，无法取消）",
           res.get("status") == "FAIL" and "已支付" in (res.get("msg") or ""), res.get("msg"))
    finally:
        cleanup()
        after = sql(f"select count(*) from music_order where user_id like 'hv-verify%'")
        cnt_p = sql(f"select count(*) from user_music_purchase where user_id like 'hv-verify%'")
        ck("清理完成：测试订单 0 / 测试权益 0", after == "0" and cnt_p == "0", f"order={after} purchase={cnt_p}")
        restored = sql(f"select id, need_vip, price from music where id in ({paid_a},{paid_b},{free_id}) order by id")
        ck("music 行 need_vip / price 已按快照还原", restored == snapshot, restored.replace("\n", " | "))

    print("\nRESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

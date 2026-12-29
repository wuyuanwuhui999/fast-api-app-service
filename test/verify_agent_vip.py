#!/usr/bin/env python3
"""agent 会员套餐工具（查询套餐 / 查询会员 / 下单需确认 / 支付需确认）回归校验。

跑法：
    cd fast-api-app-service && .venv/bin/python test/verify_agent_vip.py
    # 环境变量：AGENT_URL（FastAPI 4010 / Spring 3010）、MODEL_ID（chat_model.id）、TEST_USER_ID
    # Spring 侧跑之前需要 pay-service(3012) 已启动（agent 通过 Feign 调 pay）

覆盖（agent 的两步确认，防止模型凭空下单/支付）：
  1) 查询套餐：queryVipPackages 返回上架套餐
  2) 下单未确认：createVipOrder(confirmed=false) 只给确认话术，vip_order 不落单
  3) 用户取消：说「算了不买了」不落单
  4) 用户确认：createVipOrder(confirmed=true) 落一笔待支付订单（pay_status=0）
  5) 重复确认：同一句话再确认一次不会重复下单
  6) 支付确认：payVipOrder(confirmed=false) 只给确认话术，订单仍是待支付
  7) 确认支付：payVipOrder(confirmed=true) → pay_status=1，user_vip 生效
跑完把测试用户的订单/会员/聊天记录/Mongo 上下文清干净（独立 user_id，不碰真实用户）。
（脚本式回归校验，不是框架化测试套件；会真的调大模型，故不在 run.sh 默认用例里）
"""
import os
import subprocess
import sys

import requests

BASE = os.getenv("AGENT_URL", "http://127.0.0.1:4010")
MODEL_ID = os.getenv("MODEL_ID", "67c26c5e987a11f09150002b67a509e7")
USER_ID = os.getenv("TEST_USER_ID", "hv-verify-vip-agent")
CHAT_ID = "hv-verify-vip-agent-chat"

bad = []


def ck(label, ok, detail=None):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail is not None and detail != '' else ''}")
    if not ok:
        bad.append(label)


def mysql(sql):
    return subprocess.run(["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
                          capture_output=True, text=True).stdout.strip()


def chat(prompt, chat_id=CHAT_ID):
    r = requests.post(f"{BASE}/service/agent/chat",
                      json={"prompt": prompt, "chatId": chat_id, "modelId": MODEL_ID,
                            "showThink": False, "type": "music", "language": "zh"},
                      headers={"X-User-Id": USER_ID}, timeout=300, stream=True)
    return "".join(chunk for chunk in r.iter_content(chunk_size=None, decode_unicode=True)) if r.ok else r.text


def cleanup():
    mysql(f"delete from vip_order where user_id='{USER_ID}'")
    mysql(f"delete from user_vip where user_id='{USER_ID}'")
    mysql(f"delete from chat_history where user_id='{USER_ID}'")
    try:
        import pymongo
        pymongo.MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)["chat"]["chat_memory"] \
            .delete_many({"_id": {"$regex": "hv-verify"}})
    except Exception as e:
        print("    (跳过 MongoDB 清理:", e, ")")


def orders():
    return mysql(f"select order_no, package_name, price, pay_status from vip_order where user_id='{USER_ID}'")


def order_count():
    return int(mysql(f"select count(*) from vip_order where user_id='{USER_ID}'") or 0)


try:
    cleanup()
    print(f"1) 查询套餐（BASE={BASE}, model={MODEL_ID}）")
    reply = chat("帮我查询有哪些会员套餐")
    print("    回复:", reply[:260].replace("\n", " "))
    ck("套餐列表里有月度/季度/年度套餐", all(k in reply for k in ("月度套餐", "季度套餐", "年度套餐")))
    ck("有工具调用进度行", "正在调用工具：" in reply)

    print("2) 下单但未确认：不落单，先给确认话术")
    reply2 = chat("帮我买季度套餐")
    print("    回复:", reply2[:300].replace("\n", " "))
    ck("回复里有确认话术（套餐 + 确认）", "季度套餐" in reply2 and "确认" in reply2)
    ck("vip_order 未落单", order_count() == 0, order_count())

    print("3) 用户取消：不落单")
    reply3 = chat("算了不买了")
    print("    回复:", reply3[:160].replace("\n", " "))
    ck("取消后仍未落单", order_count() == 0, order_count())

    print("4) 用户确认购买：落一笔待支付订单（pay_status=0）")
    reply4 = chat("帮我买季度套餐")
    print("    再次确认话术:", reply4[:160].replace("\n", " "))
    reply4b = chat("确认购买")
    print("    确认回复:", reply4b[:240].replace("\n", " "))
    ck("vip_order 落单 1 笔", order_count() == 1, orders())
    ck("订单是季度套餐 / 金额 40 / 待支付(pay_status=0)",
       "季度套餐" in orders() and "40.00" in orders() and orders().split("\t")[-1] == "0", orders())
    ck("回复里有订单号", "VIP" in reply4b, reply4b[:80])

    print("5) 重复确认：不重复下单")
    reply5 = chat("确认")
    print("    回复:", reply5[:200].replace("\n", " "))
    ck("订单数仍是 1（没有重复下单）", order_count() == 1, order_count())

    order_no = orders().split("\t")[0]
    pay_chat = CHAT_ID + "-pay"   # 新会话里支付：没有「待确认支付」上下文，必须重新确认

    print("6) 支付未确认：只出支付确认话术，订单仍是待支付")
    reply6 = chat(f"帮我支付订单 {order_no}", chat_id=pay_chat)
    print("    回复:", reply6[:260].replace("\n", " "))
    ck("回复里要求确认支付", "确认" in reply6 and "支付" in reply6, reply6[:80])
    ck("订单仍是待支付(pay_status=0)", orders().split("\t")[-1] == "0", orders())

    print("7) 确认支付：pay_status=1，user_vip 生效")
    reply7 = chat("确认支付", chat_id=pay_chat)
    print("    回复:", reply7[:240].replace("\n", " "))
    ck("订单已支付(pay_status=1)", orders().split("\t")[-1] == "1", orders())
    vip = mysql(f"select last_package_id, expire_time, is_forever from user_vip where user_id='{USER_ID}'")
    ck("user_vip 已有会员记录（最近套餐=季度套餐 id=2）", vip != "" and vip.split("\t")[0] == "2", vip)
    ck("回复里提到支付成功/到期时间", "支付成功" in reply7 or "到期" in reply7, reply7[:80])
finally:
    cleanup()
    print("  还原: vip_order", order_count(), "条; user_vip",
          mysql(f"select count(*) from user_vip where user_id='{USER_ID}'"), "; chat_history",
          mysql(f"select count(*) from chat_history where user_id='{USER_ID}'"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

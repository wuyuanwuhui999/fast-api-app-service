#!/usr/bin/env python3
"""agent 单曲购买工具（createMusicOrder / payMusicOrder，两步确认）端到端校验（真的调大模型）。

跑法：
    cd fast-api-app-service && .venv/bin/python test/verify_agent_music_order.py
    # 环境变量：AGENT_URL（FastAPI 4010 / Spring 3010）、MODEL_ID、TEST_USER_ID
    # Spring 侧跑之前需要 pay-service(3012) 已启动（agent 通过 Feign 调 pay）

覆盖：
  1) 未确认：说「单独购买《…》」→ 只返回确认话术，music_order 不落单
  2) 确认下单：「确认」→ 落一笔待支付订单（pay_status=0，价格取自 music.price）
  3) 未确认支付：说「现在支付」→ 只返回支付确认话术，订单仍待支付
  4) 确认支付：「确认」→ pay_status=1，user_music_purchase 写入（永久有效）
跑完把测试用户的订单/权益/聊天记录/Mongo 上下文清干净，并还原被临时设价的 music 行。
（脚本式回归校验；会真的调大模型，故不在 run.sh 默认用例里）
"""
import os
import subprocess
import sys

import requests

BASE = os.getenv("AGENT_URL", "http://127.0.0.1:4010")
MODEL_ID = os.getenv("MODEL_ID", "67c26c5e987a11f09150002b67a509e7")
USER_ID = os.getenv("TEST_USER_ID", "hv-verify-mp-agent-e2e")
CHAT_ID = "hv-verify-mp-agent-e2e-chat"
MYSQL = ["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e"]
bad = []


def ck(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' else ''}")
    if not ok:
        bad.append(label)


def sql(statement):
    return subprocess.run(MYSQL + [statement], capture_output=True, text=True).stdout.strip()


def chat(prompt, chat_id=CHAT_ID):
    r = requests.post(f"{BASE}/service/agent/chat",
                      json={"prompt": prompt, "chatId": chat_id, "modelId": MODEL_ID,
                            "showThink": False, "type": "music", "language": "zh"},
                      headers={"X-User-Id": USER_ID}, timeout=300, stream=True)
    return "".join(chunk for chunk in r.iter_content(chunk_size=None, decode_unicode=True)) if r.ok else r.text


def cleanup():
    sql("delete from music_order where user_id like 'hv-verify%'")
    sql("delete from user_music_purchase where user_id like 'hv-verify%'")
    sql(f"delete from chat_history where user_id like 'hv-verify%'")
    try:
        import pymongo
        pymongo.MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)["chat"]["chat_memory"] \
            .delete_many({"_id": {"$regex": "hv-verify"}})
    except Exception as e:
        print("    (跳过 MongoDB 清理:", e, ")")


def main():
    # 选一个歌名在全表唯一的歌（避免模型因为多版本歌名而先追问，导致端到端断言不稳定）
    music_id = int(sql("""select m.id from music m join (
            select song_name from music where local_play_url is not null and local_play_url <> ''
            group by song_name having count(*) = 1 limit 1) u on u.song_name = m.song_name"""))
    song = sql(f"select song_name from music where id={music_id}")
    snapshot = sql(f"select need_vip, price from music where id={music_id}")
    print(f"== agent 单曲购买端到端：AGENT={BASE} model={MODEL_ID} 歌曲={music_id}《{song}》")
    try:
        cleanup()
        sql(f"update music set need_vip=1, price=3.00 where id={music_id}")

        print("1) 未确认：只说想买单曲 → 只给确认话术、不落单")
        reply = chat(f"我想单独购买《{song}》这首歌")
        print("    回复:", reply[:320].replace("\n", " "))
        ck("回复里有确认话术（确认购买单曲…3.00 元 / 永久有效）",
           "确认购买单曲" in reply and "3.00" in reply and "永久有效" in reply, reply[:120].replace("\n", " "))
        ck("未确认时没有订单",
           int(sql(f"select count(*) from music_order where user_id='{USER_ID}'") or 0) == 0)

        print("2) 确认下单：「确认」→ 落待支付订单")
        reply = chat("确认")
        print("    回复:", reply[:320].replace("\n", " "))
        order_no = sql(f"select order_no from music_order where user_id='{USER_ID}' order by id desc limit 1")
        ck("已生成待支付订单（订单号 MO…，pay_status=0，价格 3.00）",
           str(order_no).startswith("MO")
           and sql(f"select concat(pay_status, ':', price) from music_order where order_no='{order_no}'") == "0:3.00",
           order_no)
        ck("回复提示订单待支付", "待支付" in reply, reply[:120].replace("\n", " "))

        print("3) 未确认支付：说「现在支付」→ 只给支付确认话术、订单仍待支付")
        reply = chat("现在支付")
        print("    回复:", reply[:320].replace("\n", " "))
        ck("回复是支付确认话术（mock 支付 / 永久有效）",
           "确认支付单曲订单" in reply or ("确认支付" in reply and order_no in reply), reply[:120].replace("\n", " "))
        ck("未确认支付时订单仍待支付", sql(f"select pay_status from music_order where order_no='{order_no}'") == "0")

        print("4) 确认支付：「确认」→ 订单已支付 + 写入已购权益")
        reply = chat("确认")
        print("    回复:", reply[:320].replace("\n", " "))
        ck("订单已支付 pay_status=1", sql(f"select pay_status from music_order where order_no='{order_no}'") == "1")
        ck("已购权益已写入（user_music_purchase，一人一歌一条）",
           sql(f"select count(*) from user_music_purchase where user_id='{USER_ID}' and music_id={music_id}") == "1")
        ck("回复提示支付成功 / 永久有效", "支付成功" in reply and "永久有效" in reply, reply[:120].replace("\n", " "))
    finally:
        cleanup()
        sql(f"update music set need_vip={snapshot.split(chr(9))[0]}, price={snapshot.split(chr(9))[1]} where id={music_id}")
        ck("清理完成（订单 0 / 权益 0 / 聊天 0 / music 行已还原）",
           sql("select count(*) from music_order where user_id like 'hv-verify%'") == "0"
           and sql("select count(*) from user_music_purchase where user_id like 'hv-verify%'") == "0"
           and sql(f"select need_vip, price from music where id={music_id}") == snapshot)
    print("\nRESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())

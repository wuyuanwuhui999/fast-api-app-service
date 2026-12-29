#!/usr/bin/env python3
"""agent 多工具调用（ReAct：原生 tool calling）回归校验。

跑法：
    cd fast-api-app-service && .venv/bin/python test/verify_agent_multi_tool.py
    # 可选环境变量：AGENT_URL（FastAPI 4010 / Spring 3010）、MODEL_ID（chat_model.id，需支持 tool calling）

覆盖：
  1) 一句话多步：创建收藏夹 -> 查询 dj 歌曲 -> 把这批歌加进收藏夹（工具间数据传递：musicIds / favoriteName 省略）
  2) 落库结果：music_favorite_directory 有该收藏夹，music_favorite_list 有对应歌曲
  3) 单步工具：删除收藏夹（级联删掉里面的歌）
  4) 与音乐无关的问题：不调用工具，回复统一提示
跑完把测试用户的收藏夹删干净（测试数据全用独立 user_id，不碰真实用户数据）。
注意：这一步会真的调用大模型（本地 qwen3.5:9b 一次约 20~40s），所以不在 run.sh 默认用例里。
（脚本式回归校验，不是框架化测试套件）
"""
import os
import subprocess
import sys

import requests

BASE = os.getenv("AGENT_URL", "http://127.0.0.1:4010")
# 默认用 deepseek-v4-flash（在线，tool calling 稳定、8 秒左右跑完）；
# 本地 qwen3.5:9b 也能跑，但小模型偶发「不调工具直接编一句已完成」，要多试几次。
MODEL_ID = os.getenv("MODEL_ID", "67c26c5e987a11f09150002b67a509e7")
USER_ID = os.getenv("TEST_USER_ID", "hv-verify-react-agent")
CHAT_ID = "hv-verify-react-agent-chat"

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
    mysql(f"delete from music_favorite_directory where user_id='{USER_ID}'")
    mysql(f"delete from chat_history where user_id='{USER_ID}'")
    # MongoDB 会话记忆 + ReAct 工具上下文（agent_history: / agent_context: 文档）
    try:
        import pymongo
        pymongo.MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)["chat"]["chat_memory"] \
            .delete_many({"_id": {"$regex": f"hv-verify"}})
    except Exception as e:
        print("    (跳过 MongoDB 清理:", e, ")")


def dir_songs():
    out = mysql("select count(*) from music_favorite_list fl join music_favorite_directory fd on fd.id = fl.favorite_id "
                f"where fd.user_id='{USER_ID}'")
    return int(out or 0)


def dir_count():
    return int(mysql(f"select count(*) from music_favorite_directory where user_id='{USER_ID}'") or 0)


try:
    cleanup()
    print(f"1) 一句话多步：创建 dj 收藏夹 -> 查询 dj 歌曲 -> 加入收藏夹（BASE={BASE}, model={MODEL_ID}）")
    reply = chat("帮我创建一个dj收藏夹，并且把查询dj歌曲，把这些dj歌曲添加到dj收藏夹")
    print("    回复:", reply[:300].replace("\n", " "))
    ck("回复非空且不是报错", bool(reply) and "发生错误" not in reply, reply[:60])
    ck("流式进度：有「正在调用工具：」进度行", "正在调用工具：" in reply, reply[:80])
    ck("流式进度：有「· 工具名 → 结果」进度行", "· " in reply and "→" in reply)
    ck("进度行在最终回答之前", reply.find("正在调用工具：") < reply.find("<music>") if "<music>" in reply else True)
    ck("回复里提到已创建收藏夹", "创建" in reply and "收藏夹" in reply)
    ck("收藏夹已创建（music_favorite_directory 1 条）", dir_count() == 1, dir_count())
    songs = dir_songs()
    ck("歌曲已加入收藏夹（music_favorite_list > 0）", songs > 0, songs)
    ck("查询结果以 <music> 标签返回（服务端确定性生成）", "<music>" in reply and "</music>" in reply)

    print("2) 跨轮次工具上下文：同一 chatId 下一轮说「这些歌」仍能用上一轮的查询结果")
    reply_ctx = chat("帮我创建一个临时收藏夹，把这些歌全部加进去")
    print("    回复:", reply_ctx[:240].replace("\n", " "))
    tmp_songs = int(mysql("select count(*) from music_favorite_list fl join music_favorite_directory fd "
                          f"on fd.id = fl.favorite_id where fd.user_id='{USER_ID}' and fd.name like '%临时%'") or 0)
    ck("第二轮新建的「临时」收藏夹拿到了上一轮的歌", tmp_songs > 0, tmp_songs)
    ck("收藏夹变成 2 个（dj + 临时）", dir_count() == 2, dir_count())

    print("3) 单步工具：删除收藏夹（级联删掉里面的歌）")
    reply2 = chat("帮我把dj收藏夹删除掉", chat_id=CHAT_ID + "-2")
    print("    回复:", reply2[:200].replace("\n", " "))
    dj_left = int(mysql(f"select count(*) from music_favorite_directory where user_id='{USER_ID}' and name='dj'") or 0)
    ck("dj 收藏夹已删除", dj_left == 0, dj_left)
    ck("dj 里的歌也不在了（只剩「临时」的）", dir_songs() == tmp_songs, f"{dir_songs()} vs {tmp_songs}")

    print("4) 与音乐无关的问题：不调用工具，回复统一提示")
    reply3 = chat("今天天气怎么样", chat_id=CHAT_ID + "-3")
    print("    回复:", reply3[:120].replace("\n", " "))
    ck("回复「只能回答与音乐相关的问题」", "只能回答与音乐相关的问题" in reply3, reply3[:80])
    ck("无关问题不产生工具进度行", "正在调用工具：" not in reply3)

    print("5) 会话历史里不写进度行（chat_history 只存最终回答）")
    import time as _t
    _t.sleep(1.5)   # chat_history 是异步落库
    hist = mysql(f"select group_concat(content separator '||') from chat_history where user_id='{USER_ID}'")
    ck("chat_history 里没有「正在调用工具：」进度行", hist != "" and "正在调用工具：" not in hist, hist[:80])
finally:
    cleanup()
    print("  还原: 收藏夹", dir_count(), "条; chat_history",
          mysql(f"select count(*) from chat_history where user_id='{USER_ID}'"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

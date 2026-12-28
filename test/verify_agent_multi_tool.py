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
    print("    回复:", reply[:200].replace("\n", " "))
    ck("回复非空且不是报错", bool(reply) and "发生错误" not in reply, reply[:60])
    ck("回复里提到已创建收藏夹", "创建" in reply and "收藏夹" in reply)
    ck("收藏夹已创建（music_favorite_directory 1 条）", dir_count() == 1, dir_count())
    songs = dir_songs()
    ck("歌曲已加入收藏夹（music_favorite_list > 0）", songs > 0, songs)
    ck("查询结果以 <music> 标签返回（服务端确定性生成）", "<music>" in reply and "</music>" in reply)

    print("2) 单步工具：删除收藏夹（级联删掉里面的歌）")
    reply2 = chat("帮我把dj收藏夹删除掉", chat_id=CHAT_ID + "-2")
    print("    回复:", reply2[:200].replace("\n", " "))
    ck("收藏夹已删除", dir_count() == 0, dir_count())
    ck("收藏夹里的歌曲也被级联删除（无孤立行）", dir_songs() == 0, dir_songs())

    print("3) 与音乐无关的问题：不调用工具，回复统一提示")
    reply3 = chat("今天天气怎么样", chat_id=CHAT_ID + "-3")
    print("    回复:", reply3[:120].replace("\n", " "))
    ck("回复「只能回答与音乐相关的问题」", "只能回答与音乐相关的问题" in reply3, reply3[:80])
finally:
    cleanup()
    print("  还原: 收藏夹", dir_count(), "条; chat_history",
          mysql(f"select count(*) from chat_history where user_id='{USER_ID}'"))

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

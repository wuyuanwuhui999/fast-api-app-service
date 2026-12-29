#!/usr/bin/env python3
"""agent 会话列表 / 会话详情接口回归校验（getChatSessionList + getChatHistoryDetail）。

覆盖：
  1) getChatSessionList：每个 chat_id 一条（按 chat_id 分组），返回 title / lastPrompt / lastTime / turnCount，
     total = 会话数；分页（pageSize=1 只回 1 条，total 不变）；只查 tenant_id='music'（其它租户行不返回）
  2) getChatHistoryDetail：按 chatId 返回多轮对话，按时间正序（create_time ASC, id ASC），分页，total = 轮次数；
     会话不属于当前用户时返回空
  3) 旧接口 getChatHistory 已删除（404）

跑法：
    cd fast-api-app-service && .venv/bin/python test/verify_agent_chat_session.py
    # 环境变量：AGENT_URL（FastAPI 4010 / Spring 3010）、TEST_USER_ID、OTHER_USER_ID
"""
import json
import os
import subprocess
import sys

import requests

BASE = os.environ.get("AGENT_URL", "http://127.0.0.1:4010").rstrip("/")
USER_ID = os.environ.get("TEST_USER_ID", "hv-verify-session-user")
OTHER_USER_ID = os.environ.get("OTHER_USER_ID", "hv-verify-session-other")
CHAT_A = "hv-sess-a"
CHAT_B = "hv-sess-b"
CHAT_OTHER_TENANT = "hv-sess-other-tenant"

FAILED = []


def mysql(sql: str) -> str:
    r = subprocess.run(
        ["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e", sql],
        capture_output=True, text=True
    )
    return r.stdout.strip()


def ck(label: str, ok: bool, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  -- {detail}" if detail != "" else ""))
    if not ok:
        FAILED.append(label)


def cleanup():
    mysql(f"delete from chat_history where user_id in ('{USER_ID}','{OTHER_USER_ID}')")


def seed():
    rows = [
        # 会话 A：3 轮，time 递增（同一秒内靠 id 兜底）
        (CHAT_A, "第一轮：查周杰伦", "第一轮回复", "2026-01-01 10:00:00", "music"),
        (CHAT_A, "第二轮：加入收藏夹", "第二轮回复", "2026-01-01 10:01:00", "music"),
        (CHAT_A, "第三轮：分享到音乐圈", "第三轮回复", "2026-01-01 10:02:00", "music"),
        # 会话 B：1 轮，时间更晚（应排在会话 A 前面）
        (CHAT_B, "第二轮会话的提问", "第二轮会话的回复", "2026-01-02 09:00:00", "music"),
        # 其它租户的行：会话列表里不应该出现
        (CHAT_OTHER_TENANT, "其它租户的会话", "其它租户的回复", "2026-01-03 09:00:00", "other-tenant"),
        # 其它用户的会话（验证隔离）
        (CHAT_A, "别的用户的提问", "别的用户的回复", "2026-01-04 09:00:00", "music"),
    ]
    for chat_id, prompt, content, ctime, tenant in rows:
        uid = OTHER_USER_ID if prompt == "别的用户的提问" else USER_ID
        mysql(
            "insert into chat_history(user_id, tenant_id, chat_id, prompt, content, response_content, model_id, create_time) "
            f"values ('{uid}', '{tenant}', '{chat_id}', '{prompt}', '{content}', '{content}', 'test-model', '{ctime}')"
        )


def get(path: str, uid: str = USER_ID, **params):
    return requests.get(f"{BASE}{path}", params=params, headers={"X-User-Id": uid}, timeout=20)


def run():
    print("1) 准备测试数据（用户 %s）" % USER_ID)
    cleanup()
    seed()

    print("2) getChatSessionList：每个 chat_id 一条 + 只查 tenant_id=music")
    r = get("/service/agent/getChatSessionList", pageNum=1, pageSize=10)
    ck("HTTP 200 且 status=SUCCESS", r.status_code == 200 and r.json().get("status") == "SUCCESS", r.status_code)
    body = r.json()
    data = body.get("data") or []
    ids = [d.get("chatId") for d in data]
    ck("会话数 = 2（会话 A 的 3 轮合成 1 条；其它租户会话不返回）", body.get("total") == 2 and len(data) == 2, f"total={body.get('total')} ids={ids}")
    ck("按最后对话时间倒序（会话 B 在会话 A 前面）", ids == [CHAT_B, CHAT_A], ids)
    by_id = {d["chatId"]: d for d in data}
    a = by_id.get(CHAT_A, {})
    b = by_id.get(CHAT_B, {})
    ck("字段齐全（chatId/title/lastPrompt/lastTime/turnCount）",
       all(k in a for k in ("chatId", "title", "lastPrompt", "lastTime", "turnCount")))
    ck("会话 A：轮次 3、lastPrompt 是最后一轮、title 是首条提问",
       a.get("turnCount") == 3 and a.get("lastPrompt") == "第三轮：分享到音乐圈" and a.get("title") == "第一轮：查周杰伦",
       f"turnCount={a.get('turnCount')} lastPrompt={a.get('lastPrompt')} title={a.get('title')}")
    ck("会话 B：轮次 1、lastTime=2026-01-02 09:00:00", b.get("turnCount") == 1 and b.get("lastTime") == "2026-01-02 09:00:00", b.get("lastTime"))

    print("3) getChatSessionList 分页")
    r2 = get("/service/agent/getChatSessionList", pageNum=1, pageSize=1).json()
    r3 = get("/service/agent/getChatSessionList", pageNum=2, pageSize=1).json()
    ck("pageSize=1 只回 1 条、total 仍是 2", len(r2.get("data") or []) == 1 and r2.get("total") == 2, f"n={len(r2.get('data') or [])} total={r2.get('total')}")
    ck("第 2 页是会话 A（不重复、不遗漏）",
       (r2["data"][0]["chatId"], r3["data"][0]["chatId"]) == (CHAT_B, CHAT_A),
       [r2["data"][0]["chatId"], r3["data"][0]["chatId"]])

    print("4) getChatHistoryDetail：按会话返回多轮 + 时间正序 + 分页")
    d = get("/service/agent/getChatHistoryDetail", chatId=CHAT_A, pageNum=1, pageSize=10).json()
    turns = d.get("data") or []
    ck("total=3、返回 3 轮", d.get("total") == 3 and len(turns) == 3, f"total={d.get('total')} n={len(turns)}")
    ck("按时间正序（第一轮 → 第三轮）",
       [t["prompt"] for t in turns] == ["第一轮：查周杰伦", "第二轮：加入收藏夹", "第三轮：分享到音乐圈"],
       [t["prompt"] for t in turns])
    ck("字段齐全（id/userId/files/chatId/prompt/content/modelId/createTime）",
       all(k in turns[0] for k in ("id", "userId", "files", "chatId", "prompt", "content", "modelId", "createTime")))
    d2 = get("/service/agent/getChatHistoryDetail", chatId=CHAT_A, pageNum=2, pageSize=2).json()
    ck("轮次分页：第 2 页 pageSize=2 → 1 条（第三轮），total 仍为 3",
       len(d2.get("data") or []) == 1 and d2["data"][0]["prompt"] == "第三轮：分享到音乐圈" and d2.get("total") == 3,
       f"n={len(d2.get('data') or [])} total={d2.get('total')}")

    print("5) 隔离：别人的会话 / 其它租户的会话查不到")
    o = get("/service/agent/getChatHistoryDetail", chatId=CHAT_A, uid=OTHER_USER_ID).json()
    ck("其它用户查会话 A：只有自己的 1 轮（看不到 %s 的 3 轮）" % USER_ID, o.get("total") == 1 and len(o.get("data") or []) == 1, o.get("total"))
    t = get("/service/agent/getChatHistoryDetail", chatId=CHAT_OTHER_TENANT).json()
    ck("其它租户的会话：total=0", t.get("total") == 0 and not (t.get("data") or []), t.get("total"))

    print("6) 旧接口 getChatHistory 已删除")
    old = get("/service/agent/getChatHistory", pageNum=1, pageSize=10)
    ck("GET /service/agent/getChatHistory 返回 404", old.status_code == 404, old.status_code)


if __name__ == "__main__":
    try:
        run()
    finally:
        cleanup()
        left = mysql(f"select count(*) from chat_history where user_id in ('{USER_ID}','{OTHER_USER_ID}')")
        print(f"  清理: 剩余 {left} 行")
    print("\nRESULT:", "all checks passed" if not FAILED else f"{len(FAILED)} FAILED -> {FAILED}")
    sys.exit(1 if FAILED else 0)

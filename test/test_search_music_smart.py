"""searchMusic 智能搜索（searchMode=smart）接口测试。

链路：登录拿 token → nginx(4000) → gateway → music 服务
覆盖：
  1. login 生成 token
  2. 普通模式搜索（不传 searchMode）：status=SUCCESS 且返回 total
  3. 智能模式首次请求：没有缓存时调大模型生成 SQL 并存入 music_search_sql
  4. 智能模式再次请求同一 keyword：命中缓存（不再调大模型，msg=复用）
  5. 分页：pageNum=2 走同一份缓存的 SQL，只在外层加 LIMIT/OFFSET
  6. 库校验：music_search_sql 里该 (keyword, user_id) 只有一行且 sql_condition 非空

运行：
    cd fast-api-app-service
    .venv/bin/python test/test_search_music_smart.py

可用环境变量覆盖：TEST_BASE_URL / TEST_KEYWORD / TEST_MODEL_ID / TEST_TIMEOUT
"""
import hashlib
import os
import sys
from pathlib import Path
from typing import Optional

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=REPO_ROOT / ".env")
except Exception:  # .env 或 dotenv 不可用时也能跑（DB 校验会跳过）
    pass

# ---- 测试参数（按要求直接写死账号密码）----
BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:4000")
USER_ACCOUNT = "吴时吴刻"
PASSWORD = "123456"
KEYWORD = os.getenv("TEST_KEYWORD", "周杰伦")
TIMEOUT = int(os.getenv("TEST_TIMEOUT", "600"))  # 首次要等大模型生成，给足时间

MSG_GENERATED = "智能搜索：已生成查询条件"
MSG_REUSED = "智能搜索：复用已保存的查询条件"

_failures = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + detail if detail else ''}")
    if not ok:
        _failures.append(label)


def login() -> dict:
    """调用登录接口拿 token（返回整个 ResultEntity）。

    注意：库里存的是密码的 md5（前端也是先 md5 再提交），所以这里要传 md5(PASSWORD)。
    """
    url = f"{BASE_URL}/service/user/login"
    password_md5 = hashlib.md5(PASSWORD.encode("utf-8")).hexdigest()
    resp = requests.post(url, json={"userAccount": USER_ACCOUNT, "password": password_md5}, timeout=30)
    resp.raise_for_status()
    return resp.json()


def resolve_model_id() -> str:
    """取一个可用的大模型ID：优先环境变量，其次查 chat_model 表"""
    env_value = os.getenv("TEST_MODEL_ID")
    if env_value:
        return env_value
    try:
        from sqlalchemy import text
        from common.config.common_database import SessionLocal

        db = SessionLocal()
        try:
            row = db.execute(text(
                "select id from chat_model where disabled = 0 order by id limit 1"
            )).scalar()
            return row or ""
        finally:
            db.close()
    except Exception as e:
        print(f"  [WARN] 查询 chat_model 失败，无法拿到 modelId: {e}")
        return ""


def search(token: str, keyword: str, page_num: int = 1, page_size: int = 5,
           search_mode: Optional[str] = None, model_id: Optional[str] = None) -> dict:
    """调用 searchMusic 接口（token 走 Authorization 头）"""
    params = {"keyword": keyword, "pageNum": page_num, "pageSize": page_size}
    if search_mode:
        params["searchMode"] = search_mode
    if model_id:
        params["modelId"] = model_id
    resp = requests.get(
        f"{BASE_URL}/service/music/searchMusic",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def cache_rows(keyword: str, user_id: str):
    """查 music_search_sql 里该关键词的缓存行（DB 不可用时返回 None）"""
    try:
        from sqlalchemy import text
        from common.config.common_database import SessionLocal

        db = SessionLocal()
        try:
            rows = db.execute(text(
                "select id, keyword, sql_condition, full_sql, model_id from music_search_sql "
                "where keyword = :keyword and user_id = :user_id"
            ), {"keyword": keyword, "user_id": user_id}).mappings().all()
            return [dict(r) for r in rows]
        finally:
            db.close()
    except Exception as e:
        print(f"  [WARN] 查询 music_search_sql 失败，跳过库校验: {e}")
        return None


def delete_cache(keyword: str, user_id: str) -> None:
    try:
        from sqlalchemy import text
        from common.config.common_database import SessionLocal

        db = SessionLocal()
        try:
            db.execute(text("delete from music_search_sql where keyword = :keyword and user_id = :user_id"),
                       {"keyword": keyword, "user_id": user_id})
            db.commit()
        finally:
            db.close()
    except Exception as e:
        print(f"  [WARN] 清理缓存失败（不影响测试结论）: {e}")


def run() -> int:
    print(f"BASE_URL = {BASE_URL}")
    print(f"账号 = {USER_ACCOUNT} / 关键词 = {KEYWORD}")

    # ---- 1. 登录拿 token ----
    print("\n1) 登录接口生成 token")
    login_result = login()
    token = (login_result.get("data") or {}).get("token") or login_result.get("token")
    user_info = login_result.get("data") or {}
    user_id = user_info.get("id") or ""
    check("login 返回 SUCCESS", login_result.get("status") == "SUCCESS", str(login_result.get("msg")))
    check("拿到 token", bool(token), (token or "")[:24] + "...")
    check("拿到 userId", bool(user_id), str(user_id))
    if not token:
        print("\n登录失败，后续用例无法继续")
        return 1

    model_id = resolve_model_id()
    print(f"   modelId = {model_id or '(未取到)'}")

    # ---- 2. 普通模式（不传 searchMode）----
    print("\n2) 普通模式搜索（默认 normal）")
    normal = search(token, KEYWORD)
    check("普通模式 status=SUCCESS", normal.get("status") == "SUCCESS", str(normal.get("msg")))
    check("普通模式返回列表", isinstance(normal.get("data"), list), f"data 条数={len(normal.get('data') or [])}")
    check("普通模式返回 total", normal.get("total") is not None, f"total={normal.get('total')}")

    if not model_id:
        print("\n没有可用的 modelId，跳过智能模式用例")
        return 1 if _failures else 0

    # 记录测试前该关键词是否已有缓存，用于判断首次是「生成」还是「复用」，并在结束时决定是否清理
    existed_before = cache_rows(KEYWORD, user_id)
    created_by_test = existed_before is not None and len(existed_before) == 0

    # ---- 3. 智能模式：首次（无缓存 → 调大模型生成并入库）----
    print("\n3) 智能模式首次请求（无缓存则大模型生成 SQL 并入库）")
    first = search(token, KEYWORD, search_mode="smart", model_id=model_id)
    check("智能模式 status=SUCCESS", first.get("status") == "SUCCESS", str(first.get("msg")))
    check("智能模式返回列表", isinstance(first.get("data"), list), f"data 条数={len(first.get('data') or [])}")
    expected_msg = MSG_REUSED if (existed_before and len(existed_before) > 0) else MSG_GENERATED
    check(f"msg 为「{expected_msg}」", first.get("msg") == expected_msg, f"实际 msg={first.get('msg')}")

    rows_after_first = cache_rows(KEYWORD, user_id)
    if rows_after_first is not None:
        check("缓存表里已有该关键词的 SQL", len(rows_after_first) == 1, f"行数={len(rows_after_first)}")
        if rows_after_first:
            row = rows_after_first[0]
            check("sql_condition 非空（WHERE 条件）", bool((row.get("sql_condition") or "").strip()),
                  (row.get("sql_condition") or "")[:70])
            full_sql = (row.get("full_sql") or "").strip()
            check("full_sql 非空（完整 SQL 也落库）", bool(full_sql), full_sql.splitlines()[0][:60] if full_sql else "")
            check("full_sql 含 SELECT/FROM/WHERE/ORDER BY",
                  all(k in full_sql for k in ("SELECT", "FROM music", "WHERE", "ORDER BY")))
            check("full_sql 不含 LIMIT（分页由服务端追加）", "LIMIT" not in full_sql.upper())

    # ---- 4. 智能模式：再次请求同一关键词（命中缓存）----
    print("\n4) 智能模式再次请求同一 keyword（应命中缓存）")
    second = search(token, KEYWORD, search_mode="smart", model_id=model_id)
    check("第二次 status=SUCCESS", second.get("status") == "SUCCESS", str(second.get("msg")))
    check("第二次 msg=复用已保存的查询条件", second.get("msg") == MSG_REUSED, f"实际 msg={second.get('msg')}")
    check("两次返回条数一致", len(second.get("data") or []) == len(first.get("data") or []),
          f"{len(first.get('data') or [])} vs {len(second.get('data') or [])}")

    # ---- 5. 分页：同一份 SQL 加 LIMIT/OFFSET ----
    print("\n5) 智能模式分页（pageNum=2）")
    page2 = search(token, KEYWORD, page_num=2, page_size=5, search_mode="smart", model_id=model_id)
    check("第二页 status=SUCCESS", page2.get("status") == "SUCCESS", str(page2.get("msg")))
    check("第二页仍命中缓存", page2.get("msg") == MSG_REUSED, f"实际 msg={page2.get('msg')}")
    page1_ids = {item.get("id") for item in (first.get("data") or [])}
    page2_ids = {item.get("id") for item in (page2.get("data") or [])}
    check("第一页与第二页数据不重复", not (page1_ids & page2_ids),
          f"重复 id={sorted(page1_ids & page2_ids)}")

    # ---- 6. 清理：只删除本次测试新建的缓存 ----
    if created_by_test:
        print("\n6) 清理本次测试新建的缓存行")
        delete_cache(KEYWORD, user_id)
        left = cache_rows(KEYWORD, user_id)
        check("缓存已清理", left is not None and len(left) == 0, f"剩余行数={len(left) if left is not None else 'unknown'}")
    else:
        print("\n6) 该关键词测试前已有缓存，保留不删")

    print()
    if _failures:
        print(f"RESULT: {len(_failures)} 项失败 -> {_failures}")
        return 1
    print("RESULT: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(run())

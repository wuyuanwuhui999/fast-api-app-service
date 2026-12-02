#!/usr/bin/env python3
"""full_sql（完整 SQL 落库）回归校验。

跑法：cd fast-api-app-service && .venv/bin/python test/verify_full_sql.py
覆盖：表/ORM 结构、Python 与 Spring 拼装文本一致性、仓库往返、存量回填、端到端测试用例。
（属于脚本式回归校验，不是框架化测试套件）
"""

#   1) 表列 / ORM 字段 一致，full_sql 列存在且可空
#   2) Python build_music_base_sql 与 Java MusicSmartSqlBuilder.baseSql 逐字一致（跨语言契约）
#   3) 仓库往返：upsert 写 full_sql、覆盖时同步更新、DELETE 后读不到
#   4) 现有缓存行都已回填 full_sql（无 NULL）
#   5) 端到端：跑 test/test_search_music_smart.py 断言 exit 0
import os
import subprocess
import sys
from pathlib import Path

F = str(Path(__file__).resolve().parent.parent)
J = os.getenv("SPRING_REPO", "/Users/wuwenqiang/Documents/code/java/springboot3-app-service")
JH = "/Users/wuwenqiang/Library/Java/JavaVirtualMachines/temurin-21.jdk/Contents/Home"
TMP = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, F)
from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(F) / ".env")

from sqlalchemy import text

from common.config.common_database import SessionLocal
from common.services.music_sql_builder import build_music_base_sql, build_music_page_sql
from music.models.music_search_sql import MusicSearchSqlModel
from music.repositories.music_search_sql_repository import MusicSearchSqlRepository

bad = []


def ck(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + detail if detail else ''}")
    if not ok:
        bad.append(label)


CONDS = ["author_name LIKE :keyword", "", "EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mcr.category_id = mc.id WHERE mcr.music_id = music.id AND mc.category LIKE :keyword)"]

print("1) 表结构 / ORM")
db = SessionLocal()
try:
    col_rows = db.execute(text(
        "select column_name, is_nullable, data_type from information_schema.columns "
        "where table_schema='play' and table_name='music_search_sql' order by ordinal_position")).all()
    cols = {r[0]: r for r in col_rows}
    col_order = [r[0] for r in col_rows]
    ck("full_sql 列存在", "full_sql" in cols, f"类型={cols.get('full_sql')}")
    ck("full_sql 可空（老数据兼容）", "full_sql" in cols and cols["full_sql"][1] == "YES")
    ck("full_sql 紧跟在 sql_condition 之后",
       col_order.index("full_sql") == col_order.index("sql_condition") + 1)
    model_cols = {c.name for c in MusicSearchSqlModel.__table__.columns}
    ck("ORM 含 full_sql 且与表字段一致", "full_sql" in model_cols and model_cols == set(cols.keys()),
       f"库独有={set(cols) - model_cols} ORM独有={model_cols - set(cols)}")

    print("2) Python 与 Java 拼装出的完整 SQL 逐字一致")
    py = [build_music_base_sql(c) for c in CONDS]
    cp = f"{J}/music/target/classes:{J}/common/target/classes"
    javac = subprocess.run([f"{JH}/bin/javac", "-nowarn", "-cp", cp, "-d", TMP,
                            os.path.join(TMP, "VerifyFullSqlJava.java")], capture_output=True, text=True)
    ck("javac 通过", javac.returncode == 0, javac.stderr[:200])
    java = []
    if javac.returncode == 0:
        out = subprocess.run([f"{JH}/bin/java", "-cp", f"{TMP}:{cp}", "VerifyFullSqlJava"] + CONDS,
                             capture_output=True, text=True)
        java = [l.replace("\\n", "\n") for l in out.stdout.split("\n\\n") if l.strip()]
        java = [j for j in out.stdout.split("\n") if j.strip()]
        java = [j.replace("\\n", "\n") for j in java]
    ck("两端条数一致", len(java) == len(py), f"{len(java)} vs {len(py)}")
    if len(java) == len(py) and java:
        same = [a.strip() == b.strip() for a, b in zip(py, java)]
        ck("每个用例的完整 SQL 文本完全一致（忽略首尾空白）", all(same), str(same))
    ck("完整 SQL 含 SELECT/FROM/JOIN/WHERE/ORDER BY",
       all(k in py[0] for k in ("SELECT DISTINCT", "FROM music", "music_play_stat", "WHERE", "ORDER BY")))
    ck("完整 SQL 不含 LIMIT，分页 SQL 才带 LIMIT/OFFSET",
       all("LIMIT" not in s.upper() for s in py) and "LIMIT :limit OFFSET :offset" in build_music_page_sql(CONDS[0]))
    ck("空条件退化为 WHERE 1=1", "WHERE 1=1" in py[1])

    print("3) 仓库往返（跑完清理）")
    repo = MusicSearchSqlRepository(db)
    kw, uid = "hv-verify-full-" + str(os.getpid()), "hv-verify-user-full"
    repo.delete_by_keyword(kw, uid)
    try:
        repo.upsert(kw, uid, "m1", "author_name LIKE :keyword", full_sql="SQL-1")
        ck("写入时 full_sql 落库", (repo.get_by_keyword(kw, uid).full_sql or "") == "SQL-1")
        repo.upsert(kw, uid, "m2", "label LIKE :keyword", full_sql="SQL-2")
        row = repo.get_by_keyword(kw, uid)
        ck("覆盖时 full_sql 同步更新", row.full_sql == "SQL-2" and row.model_id == "m2", row.full_sql)
        cnt = db.execute(text("select count(*) from music_search_sql where keyword=:k and user_id=:u"),
                         {"k": kw, "u": uid}).scalar()
        ck("仍然只有 1 行（keyword 唯一）", cnt == 1, f"行数={cnt}")
    finally:
        repo.delete_by_keyword(kw, uid)
    ck("删除后读不到", repo.get_by_keyword(kw, uid) is None)

    print("4) 存量缓存行 full_sql 回填情况")
    missing = db.execute(text(
        "select count(*) from music_search_sql where full_sql is null or trim(full_sql) = ''")).scalar()
    total = db.execute(text("select count(*) from music_search_sql")).scalar()
    ck("没有缺 full_sql 的行", missing == 0, f"缺={missing} / 共={total}")
finally:
    db.close()

print("5) 端到端：跑 test/test_search_music_smart.py")
env = dict(os.environ, TEST_KEYWORD="周杰伦")
r = subprocess.run([f"{F}/.venv/bin/python", "test/test_search_music_smart.py"],
                   cwd=F, env=env, capture_output=True, text=True, timeout=600)
lines = [l.strip() for l in r.stdout.splitlines() if l.strip().startswith(("PASS", "FAIL"))]
ck("测试脚本 exit=0", r.returncode == 0, f"exit={r.returncode}")
ck("测试脚本 RESULT: all checks passed", "RESULT: all checks passed" in r.stdout)
ck("测试里 full_sql 相关断言通过",
   any("full_sql 非空" in l and l.startswith("PASS") for l in lines)
   and any("full_sql 不含 LIMIT" in l and l.startswith("PASS") for l in lines),
   f"共 {len(lines)} 条断言")

print()
print("RESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
sys.exit(1 if bad else 0)

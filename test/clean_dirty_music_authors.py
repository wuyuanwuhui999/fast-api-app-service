#!/usr/bin/env python3
"""清理 music_authors 脏数据：author_id 为空 且 author_name 在 music 表里查不到 -> 删除该行 + 删头像文件。

背景 / 规则（与需求一致）：
  - music_authors.author_id 是第三方系统的歌手 id，很多是空的（NULL / 0）；
  - 只处理「author_id 为空」的歌手行，满足下面任一条件就当作脏数据删除（同时删它的头像文件）：
      1) 用它的 author_name 到 music 表查 music.author_name，**查不到同名歌曲** -> 脏数据；
      2) 用它的 author_name 到 music_authors 里查，**还存在同一 author_name 且 author_id 非空的行**
         （即同一个歌手有两条记录：一条没 author_id、一条有 author_id）-> 删掉没 author_id 这条，保留有 author_id 的；
  - 其它（music 表有同名歌曲，且 music_authors 里没有同名且有 author_id 的重复行）保留；
  - 头像本地路径换算：avatar = '/static/music/images/xxx.jpg'
        本地 = <LOCAL_ROOT>/static/music/images/xxx.jpg
    （LOCAL_ROOT 默认 /Volumes/tf，nginx 的 /static/ 就是挂的 /Volumes/tf/static；
      可用 --base-path 覆盖）

用法（在 fast-api-app-service 仓库根目录执行）：
    .venv/bin/python test/clean_dirty_music_authors.py             # 直接执行：删除脏数据行 + 删对应头像文件
    .venv/bin/python test/clean_dirty_music_authors.py --dry-run   # 只预演（统计 + 列出将删除的行），不改库不删文件

说明：数据库和头像数据已经另外备份过了，脚本里**不做任何备份**，直接删除。

可选参数：
    --dry-run             只预演，不改库、不删文件（默认直接删除）
    --null-only           只处理 author_id IS NULL（默认把 author_id = 0 也算空）
    --base-path PATH      头像相对路径（/static/...）的上级目录（默认 /Volumes/tf）
    --limit N             只处理前 N 条（调试用；按 id 升序取）
    --force-avatar        头像文件即使还被别的表引用（music.cover 等）也强制删除；
                          默认跳过删除「被引用的共享头像文件」，只在报告里列出（避免把歌曲封面删坏）
    --show-all            打印全部待删除行（默认只打印前 20 条）

其它：
  - author_name 对比用的是数据库里的 `=`（utf8mb4 排序规则，大小写不敏感），只做精确匹配，不做去空格/模糊匹配；
  - 规则 2 只删「没 author_id」的那条，有 author_id 的重复行保留不动；
  - 只删除 music_authors 的行；不动 music 表；
  - 删除头像文件前会检查是否还被引用：music_authors.avatar（其它行）、music.cover、
    music_classify_relation.cover、music_order.cover、music_douyin.image / local_image；
    被引用就跳过文件删除（--force-avatar 可强制），数据库行照常删除；
  - 文件不存在 / 头像为空 / 头像不是本地相对路径（http 链接等）只统计，不报错。
"""
import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(dotenv_path=REPO_ROOT / ".env")

from sqlalchemy import text  # noqa: E402

from common.config.common_database import SessionLocal  # noqa: E402

# ============ 配置 ============
DEFAULT_BASE_PATH = "/Volumes/tf"   # 头像相对路径（/static/...）的上级目录（nginx /static/ 挂在 /Volumes/tf/static）
# 判断头像文件是否还被别的数据引用（表名, 列名）
REF_COLUMNS = [
    ("music_authors", "avatar"),
    ("music", "cover"),
    ("music_classify_relation", "cover"),
    ("music_order", "cover"),
    ("music_douyin", "image"),
    ("music_douyin", "local_image"),
]
# ==============================


def resolve_local_path(rel_path: str, base_path: str):
    """相对路径 /static/music/images/xxx.jpg -> 本地绝对路径 <base_path>/static/music/images/xxx.jpg；非本地路径返回 None。"""
    if not rel_path or not isinstance(rel_path, str):
        return None
    p = rel_path.strip()
    if not p:
        return None
    if p.startswith("http://") or p.startswith("https://"):
        return None  # 外链头像不处理
    rel = p.lstrip("/")
    base = os.path.normpath(base_path)
    full = os.path.normpath(os.path.join(base, rel))
    # 防目录穿越：必须还在 base 目录里面
    if not (full == base or full.startswith(base + os.sep)):
        return None
    return full


def table_exists(db, table_name: str) -> bool:
    row = db.execute(
        text("select count(*) from information_schema.tables "
             "where table_schema = database() and table_name = :t"),
        {"t": table_name},
    ).scalar()
    return bool(row)


def avatar_references(db, avatar: str, exclude_author_ids, existing_tables) -> list:
    """查头像文件还被哪些（表, 列）引用；返回 [(table, column, count), ...]。"""
    refs = []
    for table, column in REF_COLUMNS:
        if table not in existing_tables:
            continue
        try:
            if table == "music_authors":
                # 排除本次要删除的那些行本身
                if not exclude_author_ids:
                    continue
                placeholders = ",".join(str(int(i)) for i in exclude_author_ids)
                sql = (f"select count(*) from `{table}` "
                       f"where `{column}` = :v and id not in ({placeholders})")
                cnt = db.execute(text(sql), {"v": avatar}).scalar()
            else:
                sql = f"select count(*) from `{table}` where `{column}` = :v"
                cnt = db.execute(text(sql), {"v": avatar}).scalar()
            if cnt:
                refs.append((table, column, int(cnt)))
        except Exception as e:  # 某个表/列不存在就算了，不影响主流程
            print(f"    [warn] 检查引用失败 {table}.{column}: {e}")
    return refs


# 两条删除规则的判断（都只作用于 author_id 为空的行）：
#   规则1 no_music_match       : music 表里没有同名 author_name
#   规则2 dup_with_author_id   : music_authors 里同一 author_name 还存在 author_id 非空的行（保留有 author_id 的那条）
# 用两个「去重后的 author_name 集合」做 LEFT JOIN 一次算完（比每行相关子查询快很多）
_FROM_JOIN = """
    from music_authors a
    left join (select distinct author_name from music
               where author_name is not null) m on m.author_name = a.author_name
    left join (select distinct author_name from music_authors
               where author_id is not null and author_id <> 0 and author_name is not null) b
               on b.author_name = a.author_name
"""
_NO_MUSIC_MATCH = "(m.author_name is null)"
_DUP_WITH_AUTHOR_ID = "(b.author_name is not null)"


def _empty_author_cond(null_only: bool) -> str:
    return "a.author_id is null" if null_only else "(a.author_id is null or a.author_id = 0)"


def _dirty_where(null_only: bool) -> str:
    """脏数据条件：author_id 为空 且（music 表无同名作者 或 music_authors 里存在同名且有 author_id 的重复行）。"""
    return f"{_empty_author_cond(null_only)} and ({_NO_MUSIC_MATCH} or {_DUP_WITH_AUTHOR_ID})"


def fetch_dirty_rows(db, null_only: bool, limit: int):
    """author_id 为空 且 命中任一删除规则 -> 脏数据候选（带命中原因标记）。"""
    sql = f"""
        select a.id, a.author_id, a.author_name, a.avatar,
               ({_NO_MUSIC_MATCH}) as no_music_match,
               ({_DUP_WITH_AUTHOR_ID}) as dup_with_author_id
        {_FROM_JOIN}
        where {_dirty_where(null_only)}
        order by a.id
    """
    if limit and limit > 0:
        sql += " limit :limit"
        params = {"limit": limit}
    else:
        params = {}
    return [dict(r) for r in db.execute(text(sql), params).mappings().all()]


def row_reason(row) -> str:
    """这一行为什么被判定成脏数据。"""
    reasons = []
    if row.get("no_music_match"):
        reasons.append("music 表无同名作者")
    if row.get("dup_with_author_id"):
        reasons.append("music_authors 有同名且有 author_id 的重复行")
    return "；".join(reasons) if reasons else "-"


def fetch_stats(db, null_only: bool):
    """返回 (空 author_id 总行数, 脏数据行数, 规则1命中数, 规则2命中数)。"""
    sql = f"""
        select count(*) as total_empty,
               coalesce(sum({_NO_MUSIC_MATCH}), 0) as cnt_no_music,
               coalesce(sum({_DUP_WITH_AUTHOR_ID}), 0) as cnt_dup,
               coalesce(sum(({_NO_MUSIC_MATCH}) or ({_DUP_WITH_AUTHOR_ID})), 0) as cnt_dirty
        {_FROM_JOIN}
        where {_empty_author_cond(null_only)}
    """
    row = db.execute(text(sql)).mappings().first() or {}
    return int(row.get("total_empty") or 0), int(row.get("cnt_dirty") or 0), \
        int(row.get("cnt_no_music") or 0), int(row.get("cnt_dup") or 0)


def main():
    parser = argparse.ArgumentParser(description="清理 music_authors 脏数据（author_id 为空且 music 表无同名作者）+ 删头像文件")
    parser.add_argument("--dry-run", action="store_true", help="只预演，不改库、不删文件（默认直接删除）")
    parser.add_argument("--null-only", action="store_true", help="只处理 author_id IS NULL（默认 0 也算空）")
    parser.add_argument("--base-path", default=DEFAULT_BASE_PATH, help=f"头像相对路径（/static/...）的上级目录（默认 {DEFAULT_BASE_PATH}）")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 条（按 id 升序；0=全部）")
    parser.add_argument("--force-avatar", action="store_true", help="被其它表引用的头像文件也强制删除（默认跳过）")
    parser.add_argument("--show-all", action="store_true", help="打印全部待删除行（默认只打印前 20 条）")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        empty_label = "author_id IS NULL" if args.null_only else "author_id IS NULL 或 =0"
        print(f"== 清理 music_authors 脏数据（{empty_label} 且 [music 表无同名作者 或 music_authors 有同名且有 author_id 的重复行]）"
              f"  模式：{'预演(dry-run，不改库不删文件)' if args.dry_run else '执行删除（不备份，直接删）'}")
        print(f"   头像根目录：{args.base_path}")

        total_empty, dirty_total, cnt_no_music, cnt_dup = fetch_stats(db, args.null_only)
        dirty_rows = fetch_dirty_rows(db, args.null_only, args.limit)
        kept = total_empty - dirty_total
        print(f"   空 author_id 的歌手行：{total_empty} 条（保留 {kept} 条；脏数据 {dirty_total} 条）")
        print(f"   脏数据原因：music 表无同名作者 {cnt_no_music} 条；"
              f"music_authors 里存在同名且有 author_id 的重复行 {cnt_dup} 条（两类可能重叠）")
        if args.limit and args.limit > 0:
            print(f"   本次 --limit {args.limit}，只处理前 {len(dirty_rows)} 条")
        if not dirty_rows:
            print("   没有需要清理的脏数据，结束。")
            return 0

        dirty_ids = [int(r["id"]) for r in dirty_rows]
        existing_tables = {t for t, _ in REF_COLUMNS if table_exists(db, t)}

        # 逐条检查头像文件：路径、是否存在、是否被其它数据引用
        plan = []          # 每行：(row, local_path, exists, refs)
        for r in dirty_rows:
            local = resolve_local_path(r.get("avatar"), args.base_path)
            exists = bool(local and os.path.isfile(local))
            refs = avatar_references(db, r.get("avatar"), dirty_ids, existing_tables) if exists else []
            plan.append((r, local, exists, refs))

        with_avatar = [p for p in plan if p[1]]
        exists_files = [p for p in plan if p[2]]
        shared_files = sorted({p[1] for p in exists_files if p[3]})
        deletable_files = sorted({p[1] for p in exists_files if not p[3]})
        missing_files = [p for p in with_avatar if not p[2]]
        print(f"   脏数据 {len(dirty_rows)} 条：带头像 {len(with_avatar)} 条（文件存在 {len(exists_files)} 条，"
              f"文件不存在 {len(missing_files)} 条）；"
              f"去重后可删头像文件 {len(deletable_files)} 个；被其它数据引用、默认不删的 {len(shared_files)} 个")
        if shared_files:
            print("   仍被其它数据引用的头像文件（默认跳过删除；--force-avatar 可强制删）：")
            for p in shared_files:
                who = next((x for x in plan if x[1] == p), None)
                print(f"     - {p}  引用：{who[3] if who else ''}")

        print("   待删除的 music_authors 行：")
        show = plan if args.show_all else plan[:20]
        for r, local, exists, refs in show:
            print(f"     id={r['id']}  author_id={r['author_id']}  author_name={r['author_name']!r}  "
                  f"avatar={r['avatar']!r}  file={'存在' if exists else ('无' if not local else '缺失')}  "
                  f"原因={row_reason(r)}")
        if len(show) < len(plan):
            print(f"     ... 共 {len(plan)} 条（加 --show-all 可全部打印）")

        if args.dry_run:
            print("\n== 预演结束：没有改库也没有删文件。去掉 --dry-run 就会直接删除。")
            return 0

        # 1) 删库（分批 DELETE，一个事务提交）
        deleted_rows = 0
        try:
            batch = 500
            for i in range(0, len(dirty_ids), batch):
                chunk = dirty_ids[i:i + batch]
                placeholders = ",".join(str(int(x)) for x in chunk)
                res = db.execute(text(f"delete from music_authors where id in ({placeholders})"))
                deleted_rows += res.rowcount or 0
            db.commit()
        except Exception:
            db.rollback()
            raise
        print(f"\n1) 已删除 music_authors 行：{deleted_rows} 条（预期 {len(dirty_rows)} 条）")

        # 2) 删头像文件（去重；被引用且没 --force-avatar 的跳过）
        files_deleted, files_skipped, files_failed = [], [], []
        for p in deletable_files:
            try:
                os.remove(p)
                files_deleted.append(p)
            except FileNotFoundError:
                files_skipped.append((p, "不存在"))
            except Exception as e:
                files_failed.append((p, str(e)))
        if args.force_avatar:
            for p in shared_files:
                try:
                    os.remove(p)
                    files_deleted.append(p)
                except FileNotFoundError:
                    files_skipped.append((p, "不存在"))
                except Exception as e:
                    files_failed.append((p, str(e)))
        print(f"2) 已删除头像文件：{len(files_deleted)} 个；跳过 {len(files_skipped)} 个；失败 {len(files_failed)} 个")
        if shared_files and not args.force_avatar:
            print(f"   被其它数据引用而保留的头像文件：{len(shared_files)} 个（--force-avatar 可强制删除）")
        for p, err in files_failed:
            print(f"   [失败] {p}: {err}")

        # 3) 收尾核对（两条规则都算）
        left = db.execute(text(
            f"select count(*) {_FROM_JOIN} where {_dirty_where(args.null_only)}"
        )).scalar()
        print(f"3) 收尾核对：库里剩余的脏数据（同条件）{int(left)} 条")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())

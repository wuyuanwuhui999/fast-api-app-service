#!/usr/bin/env python3
"""回填 music_authors.author_id：author_id 为空的歌手，用 author_name 去 music 表查 music.author_id 写回去。

背景 / 规则：
  - music_authors.author_id 是第三方系统的歌手 id，很多为空（NULL / 0）；
  - 用 music_authors.author_name 到 music 表查 music.author_name 相同的歌曲，取出 music.author_id：
      * 同一个 author_name 在 music 表里只对应 1 个数字 author_id（绝大多数） -> 回填到 music_authors.author_id；
      * 对应多个不同的 author_id（冲突，如 LYn/Lyn、Marilyn Manson 等）-> 默认跳过并列出候选，
        可加 --pick-most-common 选「歌曲数最多」的那个（第一名唯一才选，并列打平仍跳过）；
      * music 表里查不到 author_id / author_id 非纯数字 / author_id = 0（表示无 id） -> 跳过并列出；
  - author_name 对比用的是数据库里的 `=`（utf8mb4 排序规则，大小写不敏感），与 clean_dirty_music_authors.py 一致；
  - 只更新 author_id 为空（NULL / 0）的行，已有 author_id 的行不动；不备份（数据已另外备份），直接更新。

用法（在 fast-api-app-service 仓库根目录执行）：
    .venv/bin/python test/update_music_authors_author_id.py                    # 直接更新（默认）
    .venv/bin/python test/update_music_authors_author_id.py --dry-run          # 只预演，不改库
    .venv/bin/python test/update_music_authors_author_id.py --pick-most-common # 冲突时选歌曲数最多的 id

可选参数：
    --dry-run             只预演（统计 + 列出将更新的行），不改库（默认直接更新）
    --pick-most-common    冲突（多个不同 author_id）时，选歌曲数最多的那个；并列打平仍跳过
    --show-all            打印全部将更新的行（默认只打印前 20 条）
    --limit N             只处理前 N 条待更新记录（调试用）
"""
import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(dotenv_path=REPO_ROOT / ".env")

from sqlalchemy import text  # noqa: E402

from common.config.common_database import SessionLocal  # noqa: E402

INT_MAX = 2147483647
NUMERIC_RE = re.compile(r"^\d+$")


def fetch_empty_rows(db):
    """music_authors 里 author_id 为空（NULL / 0）的歌手行。"""
    rows = db.execute(text(
        "select id, author_id, author_name from music_authors "
        "where author_id is null or author_id = 0 order by id"
    )).mappings().all()
    return [dict(r) for r in rows]


def fetch_candidates(db):
    """查每个空 author_id 的歌手在 music 表里对应的 author_id 及歌曲数（按歌曲数倒序）。"""
    rows = db.execute(text("""
        select a.id as author_row_id, m.author_id as music_author_id, count(*) as songs
        from music_authors a
        join music m on m.author_name = a.author_name
        where (a.author_id is null or a.author_id = 0)
          and m.author_id is not null and trim(m.author_id) <> ''
        group by a.id, m.author_id
        order by a.id, songs desc
    """)).mappings().all()
    result = {}
    for r in rows:
        result.setdefault(int(r["author_row_id"]), []).append((str(r["music_author_id"]).strip(), int(r["songs"])))
    return result


def plan_updates(empty_rows, candidates, pick_most_common: bool, limit: int):
    """算出每一行怎么处理：updates / conflicts / non_numeric / no_match。"""
    updates = []        # (id, author_name, old_author_id, new_author_id, songs)
    conflicts = []      # (id, author_name, [(author_id, songs), ...])
    non_numeric = []    # (id, author_name, [music.author_id, ...])
    no_match = []       # (id, author_name)

    for row in empty_rows:
        rid = int(row["id"])
        name = row.get("author_name")
        cands = candidates.get(rid) or []
        if not cands:
            no_match.append((rid, name))
            continue
        # music.author_id = '0' 表示没有 id（未知歌手等），也不能用
        bad = [c for c, _ in cands if not NUMERIC_RE.match(c) or int(c) <= 0]
        if bad:
            non_numeric.append((rid, name, bad))
            continue
        if len(cands) == 1:
            aid, songs = cands[0]
            if int(aid) > INT_MAX:
                non_numeric.append((rid, name, [aid + " (超过 int 范围)"]))
            else:
                updates.append((rid, name, row.get("author_id"), int(aid), songs))
            continue
        # 多个不同 author_id -> 冲突
        if pick_most_common and cands[0][1] > cands[1][1]:
            aid, songs = cands[0]
            updates.append((rid, name, row.get("author_id"), int(aid), songs))
        else:
            conflicts.append((rid, name, cands))

    if limit and limit > 0:
        updates = updates[:limit]
    return updates, conflicts, non_numeric, no_match


def main():
    parser = argparse.ArgumentParser(description="用 music.author_id 回填 music_authors 里 author_id 为空的歌手")
    parser.add_argument("--dry-run", action="store_true", help="只预演，不改库（默认直接更新）")
    parser.add_argument("--pick-most-common", action="store_true", help="冲突（多个 author_id）时选歌曲数最多的；并列打平仍跳过")
    parser.add_argument("--show-all", action="store_true", help="打印全部将更新的行（默认只打印前 20 条）")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 条待更新记录（调试用）")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        print(f"== 回填 music_authors.author_id（用 music.author_id）"
              f"  模式：{'预演(dry-run，不改库)' if args.dry_run else '执行更新（不备份，直接更新）'}"
              f"{'  冲突取歌曲数最多' if args.pick_most_common else ''}")

        empty_rows = fetch_empty_rows(db)
        print(f"   author_id 为空（NULL/0）的歌手行：{len(empty_rows)} 条")
        if not empty_rows:
            print("   没有需要回填的数据，结束。")
            return 0

        candidates = fetch_candidates(db)
        updates, conflicts, non_numeric, no_match = plan_updates(
            empty_rows, candidates, args.pick_most_common, args.limit
        )
        print(f"   可唯一匹配并回填：{len(updates)} 条（music 表里只有一个 author_id）")
        if args.limit and args.limit > 0:
            print(f"   本次 --limit {args.limit}，只处理前 {len(updates)} 条")
        print(f"   冲突跳过（music 表里对应多个 author_id）：{len(conflicts)} 条"
              f"{'' if args.pick_most_common else '（可加 --pick-most-common 选歌曲数最多的）'}")
        print(f"   非纯数字 / 无效(0) / 超范围跳过：{len(non_numeric)} 条")
        print(f"   music 表里查不到 author_id 跳过：{len(no_match)} 条")

        print("   将回填的行（id / author_name / 新 author_id / 对应歌曲数）：")
        show = updates if args.show_all else updates[:20]
        for rid, name, old, new_id, songs in show:
            print(f"     id={rid}  author_name={name!r}  author_id: {old!r} -> {new_id}  （music 里 {songs} 首歌）")
        if len(show) < len(updates):
            print(f"     ... 共 {len(updates)} 条（加 --show-all 可全部打印）")

        if conflicts:
            print("   冲突未处理（同名对应多个 author_id）：")
            for rid, name, cands in conflicts:
                cand_text = "、".join(f"{c}({n}首)" for c, n in cands)
                print(f"     id={rid}  author_name={name!r}  候选：{cand_text}")
        if non_numeric:
            print("   非纯数字 / 无效(0) / 超范围未处理：")
            for rid, name, bad in non_numeric:
                print(f"     id={rid}  author_name={name!r}  music.author_id={bad}")
        if no_match:
            print("   music 表查不到 author_id 未处理：")
            for rid, name in no_match:
                print(f"     id={rid}  author_name={name!r}")

        if args.dry_run:
            print("\n== 预演结束：没有改库。去掉 --dry-run 就会直接更新。")
            return 0

        if not updates:
            print("\n   没有可回填的行，未做任何更新。")
            return 0

        # 执行更新（分批 UPDATE，一个事务提交）
        updated = 0
        try:
            batch = 500
            for i in range(0, len(updates), batch):
                for rid, name, old, new_id, songs in updates[i:i + batch]:
                    res = db.execute(text(
                        "update music_authors set author_id = :aid "
                        "where id = :id and (author_id is null or author_id = 0)"
                    ), {"aid": new_id, "id": rid})
                    updated += res.rowcount or 0
            db.commit()
        except Exception:
            db.rollback()
            raise
        print(f"\n1) 已更新 music_authors.author_id：{updated} 条（预期 {len(updates)} 条）")

        left = db.execute(text(
            "select count(*) from music_authors where author_id is null or author_id = 0"
        )).scalar()
        print(f"2) 收尾核对：剩余 author_id 为空（NULL/0）的歌手行 {int(left)} 条"
              f"（其中冲突/无匹配/无效未处理 {len(conflicts) + len(no_match) + len(non_numeric)} 条）")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())

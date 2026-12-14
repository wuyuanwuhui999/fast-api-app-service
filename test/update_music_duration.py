#!/usr/bin/env python3
"""批量读取本地音乐文件，把歌曲总时长回写到 music.duration（秒）。

用法（在 fast-api-app-service 目录下执行）：
    .venv/bin/python test/update_music_duration.py                    # 处理所有 duration=0 的歌（可反复执行，断点续跑）
    .venv/bin/python test/update_music_duration.py --limit 100        # 先试 100 首
    .venv/bin/python test/update_music_duration.py --dry-run          # 只解析、不写库（看看能不能读到文件/时长）
    .venv/bin/python test/update_music_duration.py --all              # 重算全部（含 duration 已有值的）
    .venv/bin/python test/update_music_duration.py --workers 16       # 并发数（默认 8）

说明：
- 文件路径由 music.local_play_url 推导：/static/music/kugou/xxx.mp3 -> <static_root>/music/kugou/xxx.mp3
  static_root 默认 /Volumes/tf/static（nginx 的 /static/ alias），可用 --static-root 或环境变量 STATIC_ROOT 覆盖。
- 时长用 ffprobe 读取（macOS: brew install ffmpeg），取 format.duration 四舍五入成整数秒。
- 找不到文件 / 读不出时长的行保持原值（0），不计入更新，最后汇总打印。
- 默认只处理 duration = 0 的行，所以中途 Ctrl-C 后重跑会接着处理剩下的。
"""
import argparse
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(dotenv_path=REPO_ROOT / ".env")

from sqlalchemy import text

from common.config.common_database import SessionLocal  # noqa: E402

DEFAULT_STATIC_ROOT = os.getenv("STATIC_ROOT", "/Volumes/tf/static")


def resolve_audio_path(local_play_url: str, static_root: str):
    """把 music.local_play_url 还原成本地文件路径（兼容 /static/... 和绝对路径两种历史写法）。"""
    if not local_play_url:
        return None
    p = local_play_url.strip()
    if not p:
        return None
    if p.startswith("/static/"):
        return os.path.join(static_root, p[len("/static/"):])
    if os.path.isabs(p):
        if os.path.exists(p):
            return p
        if "/static/" in p:  # 老数据写的是别的机器上的绝对路径，按 /static/ 之后的部分映射过来
            return os.path.join(static_root, p.split("/static/", 1)[1])
        return p
    return os.path.join(static_root, p)


def probe_duration(path: str, ffprobe: str):
    """返回整数秒；文件不存在 / 解析失败返回 None。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30
        )
        raw = (out.stdout or "").strip()
        if not raw or raw == "N/A":
            return None
        seconds = float(raw)
        if seconds <= 0:
            return None
        return int(round(seconds))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="回写 music.duration（秒）")
    ap.add_argument("--static-root", default=DEFAULT_STATIC_ROOT, help="静态文件根目录（对应 /static/）")
    ap.add_argument("--workers", type=int, default=8, help="并发线程数")
    ap.add_argument("--batch", type=int, default=200, help="每批写库条数")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少行（0=不限）")
    ap.add_argument("--all", action="store_true", help="重算所有行（默认只处理 duration=0 的行）")
    ap.add_argument("--dry-run", action="store_true", help="只解析不写库")
    ap.add_argument("--ffprobe", default="ffprobe", help="ffprobe 可执行文件路径")
    args = ap.parse_args()

    if subprocess.run(["which", args.ffprobe], capture_output=True).returncode != 0:
        print(f"[ERROR] 找不到 {args.ffprobe}，请先安装 ffmpeg（brew install ffmpeg），或用 --ffprobe 指定路径")
        sys.exit(1)
    if not os.path.isdir(args.static_root):
        print(f"[WARN] 静态目录不存在: {args.static_root}（可用 --static-root 指定，例如 /Volumes/tf/static）")

    db = SessionLocal()
    try:
        where = "" if args.all else "WHERE duration = 0"
        sql = f"SELECT id, local_play_url FROM music {where} ORDER BY id"
        if args.limit > 0:
            sql += f" LIMIT {int(args.limit)}"
        rows = db.execute(text(sql)).mappings().all()
        total = len(rows)
        print(f"待处理 {total} 行 | static_root={args.static_root} | workers={args.workers} | dry_run={args.dry_run}")
        if total == 0:
            print("没有需要处理的行（duration 都已有值；要重算请加 --all）")
            return

        lock = threading.Lock()
        stats = {"ok": 0, "no_url": 0, "no_file": 0, "failed": 0}
        pending: list = []          # [(id, duration)]
        start = time.time()
        last_log = start

        def flush(force: bool = False):
            """攒够一批就写库。"""
            if not pending or args.dry_run:
                if force:
                    pending.clear()
                return
            if not force and len(pending) < args.batch:
                return
            batch, pending[:] = pending[:], []
            db.execute(
                text("UPDATE music SET duration = :d WHERE id = :i"),
                [{"d": d, "i": i} for i, d in batch]
            )
            db.commit()

        def handle(row):
            nonlocal last_log
            local_play_url = row["local_play_url"]
            path = resolve_audio_path(local_play_url, args.static_root)
            with lock:
                if not path:
                    stats["no_url"] += 1
                    return
                if not os.path.isfile(path):
                    stats["no_file"] += 1
                    return
            seconds = probe_duration(path, args.ffprobe)
            with lock:
                if seconds is None:
                    stats["failed"] += 1
                    return
                stats["ok"] += 1
                pending.append((row["id"], seconds))
                flush()
                done = stats["ok"] + stats["no_url"] + stats["no_file"] + stats["failed"]
                now = time.time()
                if now - last_log >= 5 or done == total:
                    elapsed = now - start
                    speed = done / elapsed if elapsed > 0 else 0
                    eta = (total - done) / speed if speed > 0 else 0
                    print(f"  {done}/{total}  已更新={stats['ok']} 缺文件={stats['no_file']} "
                          f"无法解析={stats['failed']} 无地址={stats['no_url']}  "
                          f"{speed:.1f} 首/秒  ETA {eta:.0f}s", flush=True)
                    last_log = now

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(handle, rows))

        flush(force=True)
        elapsed = time.time() - start
        print(f"\n完成：{total} 行，用时 {elapsed:.1f}s")
        print(f"  已回写 duration: {stats['ok']} 行{'(dry-run 未写库)' if args.dry_run else ''}")
        print(f"  无 local_play_url : {stats['no_url']}")
        print(f"  文件不存在         : {stats['no_file']}")
        print(f"  解析失败           : {stats['failed']}")
        left = db.execute(text("SELECT COUNT(*) FROM music WHERE duration = 0")).scalar()
        print(f"  库里 duration=0 剩余: {left}")
    finally:
        db.close()


if __name__ == "__main__":
    main()

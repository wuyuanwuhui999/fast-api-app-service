"""播放统计仓储：4 张统计表的 UPSERT 自增（播放次数 + 播放时长）。

mysql 特有语法（INSERT ... ON DUPLICATE KEY UPDATE + IF / GREATEST），全部原生 SQL；
异步任务会 new 独立 Session 调用（不共用请求的 Session）。"""
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.logger import logger


class MusicPlayStatRepository:
    """播放统计仓储：4 张统计表的 UPSERT 自增（播放次数 + 播放时长）。"""

    def __init__(self, db: Session):
        self.db = db

    def increment_music_user_play_stat(self, user_id: str, music_id: int, play_time: Optional[datetime] = None) -> None:
        """用户维度统计表自增（user_id, music_id 唯一，播放一次 +1，同时刷新 last_play_time/update_time）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_user_play_stat
                (user_id, music_id, play_count, first_play_time, last_play_time, create_time, update_time)
            VALUES (:user_id, :music_id, 1, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                play_count = play_count + 1,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"user_id": user_id, "music_id": music_id, "play_time": play_time})

    def increment_music_play_stat(self, music_id: int, play_time: Optional[datetime] = None) -> None:
        """歌曲维度统计表自增（music_id 唯一，播放一次 +1，同时刷新 last_play_time/update_time）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_play_stat
                (music_id, play_count, first_play_time, last_play_time, create_time, update_time)
            VALUES (:music_id, 1, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                play_count = play_count + 1,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"music_id": music_id, "play_time": play_time})

    def increment_category_play_stat(self, category_id: int, play_time: Optional[datetime] = None) -> None:
        """类别维度统计表自增（category_id 唯一，播放一次 +1，同时刷新 last_play_time/update_time）

        只有前端在 insertMusicRecord 里传了 categoryId 才会走到这里。
        """
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_category_play_stat
                (category_id, play_count, first_play_time, last_play_time, create_time, update_time)
            VALUES (:category_id, 1, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                play_count = play_count + 1,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"category_id": category_id, "play_time": play_time})

    def increment_music_user_category_play_stat(self, user_id: str, category_id: int,
                                                play_time: Optional[datetime] = None) -> None:
        """用户×类别统计表自增（(user_id, category_id) 唯一，播放一次 +1）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_user_category_play_stat
                (user_id, category_id, play_count, first_play_time, last_play_time, create_time, update_time)
            VALUES (:user_id, :category_id, 1, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                play_count = play_count + 1,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"user_id": user_id, "category_id": category_id, "play_time": play_time})

    # ---------- 播放时长（play_duration / total_play_duration） ----------

    def increment_music_user_play_stat_duration(self, user_id: str, music_id: int, duration: int,
                                                play_time: Optional[datetime] = None) -> None:
        """用户维度统计表累加播放时长（不动 play_count）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_user_play_stat
                (user_id, music_id, play_count, total_play_duration, first_play_time, last_play_time, create_time, update_time)
            VALUES (:user_id, :music_id, 0, :duration, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                total_play_duration = total_play_duration + :duration,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"user_id": user_id, "music_id": music_id, "duration": duration, "play_time": play_time})

    def increment_music_play_stat_duration(self, music_id: int, duration: int,
                                           play_time: Optional[datetime] = None) -> None:
        """歌曲维度统计表累加播放时长（不动 play_count）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_play_stat
                (music_id, play_count, total_play_duration, first_play_time, last_play_time, create_time, update_time)
            VALUES (:music_id, 0, :duration, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                total_play_duration = total_play_duration + :duration,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"music_id": music_id, "duration": duration, "play_time": play_time})

    def increment_category_play_stat_duration(self, category_id: int, duration: int,
                                              play_time: Optional[datetime] = None) -> None:
        """类别维度统计表累加播放时长（不动 play_count）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_category_play_stat
                (category_id, play_count, total_play_duration, first_play_time, last_play_time, create_time, update_time)
            VALUES (:category_id, 0, :duration, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                total_play_duration = total_play_duration + :duration,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"category_id": category_id, "duration": duration, "play_time": play_time})

    def increment_music_user_category_play_stat_duration(self, user_id: str, category_id: int, duration: int,
                                                         play_time: Optional[datetime] = None) -> None:
        """用户×类别统计表累加播放时长（不动 play_count）"""
        play_time = play_time or datetime.now()
        self.db.execute(text("""
            INSERT INTO music_user_category_play_stat
                (user_id, category_id, play_count, total_play_duration, first_play_time, last_play_time, create_time, update_time)
            VALUES (:user_id, :category_id, 0, :duration, :play_time, :play_time, NOW(), NOW())
            ON DUPLICATE KEY UPDATE
                total_play_duration = total_play_duration + :duration,
                first_play_time = IF(first_play_time IS NULL, :play_time, first_play_time),
                last_play_time = IF(last_play_time IS NULL, :play_time, GREATEST(last_play_time, :play_time)),
                update_time = NOW()
        """), {"user_id": user_id, "category_id": category_id, "duration": duration, "play_time": play_time})

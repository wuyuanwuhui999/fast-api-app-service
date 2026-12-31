"""播放记录仓储：插入播放记录 / 播放记录列表 / 播放时长累加相关查询。

music_record 单表插入用 ORM；播放记录列表（music_user_play_stat JOIN music）与 FOR UPDATE / 原子更新用原生 SQL。"""
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.logger import logger

from music.models.music_record import MusicRecordModel
from music.schemas.music_record_schema import MusicRecordResponseSchema
from music.repositories.music_mapper import music_to_dict


class MusicRecordRepository:
    """播放记录仓储：插入播放记录 / 播放记录列表 / 播放时长累加相关查询。"""

    def __init__(self, db: Session):
        self.db = db

    def get_music_record_with_times(
        self,
        user_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        page_num: int = 1,
        page_size: int = 20
    ) -> Tuple[List[Dict[str, Any]], int]:
        """获取用户播放记录：music_user_play_stat JOIN music（多表查询 → 原生 SQL）。

        说明（与 Spring 项目 MusicMapper.getMusicRecord 保持一致）：
        1. music_user_play_stat 是「每用户每首歌的播放次数」汇总表，(user_id, music_id) 唯一，
           所以天然按音乐去重，不需要再对 music_record 做 GROUP BY；
        2. 统计表的 play_count 就是接口返回的 times（听过的次数）；
        3. 按最近播放时间 last_play_time 倒序（等价于原来按 MAX(create_time) 倒序）；
        4. 时间范围过滤作用在 last_play_time 上。

        Args:
            user_id: 用户ID
            start_date: 开始时间（可选）
            end_date: 结束时间（可选）
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            conditions = ["s.user_id = :user_id"]
            params: Dict[str, Any] = {"user_id": user_id}
            if start_date:
                conditions.append("s.last_play_time >= :start_date")
                params["start_date"] = start_date
            if end_date:
                conditions.append("s.last_play_time <= :end_date")
                params["end_date"] = end_date
            where_sql = " AND ".join(conditions)

            # ==================== 总数 ====================
            total = self.db.execute(
                text(f"""
                    SELECT COUNT(*)
                    FROM music_user_play_stat s
                    INNER JOIN music m ON m.id = s.music_id
                    WHERE {where_sql}
                """),
                params,
            ).scalar() or 0

            if total == 0:
                return [], 0

            # ==================== 按最近播放时间倒序分页 ====================
            offset = (page_num - 1) * page_size
            rows = self.db.execute(
                text(f"""
                    SELECT m.*, s.play_count AS times
                    FROM music_user_play_stat s
                    INNER JOIN music m ON m.id = s.music_id
                    WHERE {where_sql}
                    ORDER BY s.last_play_time DESC, s.music_id DESC
                    LIMIT :offset, :page_size
                """),
                {**params, "offset": offset, "page_size": page_size},
            ).mappings().all()

            # ==================== 构建返回数据（times 取统计表的 play_count） ====================
            music_list = []
            for row in rows:
                music_dict = music_to_dict(row)
                music_dict["times"] = int(row["times"]) if row["times"] else 0
                music_list.append(music_dict)

            return music_list, total

        except Exception as e:
            logger.error(f"获取音乐播放记录失败: {str(e)}", exc_info=True)
            return [], 0

    def insert_music_record(
        self,
        music_id: int,
        user_id: str,
        platform: Optional[str] = None,
        version: Optional[str] = None,
        device: Optional[str] = None,
        category_id: Optional[int] = None
    ) -> Optional[MusicRecordResponseSchema]:
        """
        插入音乐播放记录

        Args:
            music_id: 音乐ID
            user_id: 用户ID
            platform: 播放平台（可选）
            version: App版本号（可选）
            device: 设备型号（可选）
            category_id: 播放时所在类别id（可选；前端没传就存 NULL）

        Returns:
            Optional[MusicRecordResponseSchema]: 创建的记录，失败返回None
        """
        try:

            now = datetime.now()
            db_record = MusicRecordModel(
                music_id=music_id,
                # 前端从分类列表播放时会传 category_id；没传就存 NULL（历史数据也全是 NULL）
                category_id=category_id if (category_id and category_id > 0) else None,
                user_id=user_id,
                platform=platform,
                version=version,
                device=device,
                # 显式写入播放时间（表里的 create_time 原来是 DEFAULT NULL，靠默认值会落空，
                # 导致「最近播放时间 / 时间范围统计」不准）
                create_time=now,
                update_time=now
            )

            self.db.add(db_record)
            self.db.commit()
            self.db.refresh(db_record)

            return MusicRecordResponseSchema.model_validate(db_record)

        except Exception as e:
            self.db.rollback()
            logger.error(f"插入音乐播放记录失败: {str(e)}", exc_info=True)
            return None

    def get_music_record_for_update(self, record_id: int, user_id: str):
        """按 id + user_id 取播放记录并加行锁（SELECT ... FOR UPDATE），播放时长上报用"""
        return self.db.execute(text("""
            SELECT id, music_id, category_id, user_id, play_duration, create_time
            FROM music_record
            WHERE id = :record_id AND user_id = :user_id
            FOR UPDATE
        """), {"record_id": record_id, "user_id": user_id}).mappings().first()

    def get_music_total_duration(self, music_id: int) -> Optional[int]:
        """取歌曲总时长（music.duration，秒），上报时长上限校验用"""
        row = self.db.execute(text("SELECT duration FROM music WHERE id = :music_id"),
                              {"music_id": music_id}).first()
        return int(row[0]) if row and row[0] else None

    def update_music_record_play_duration(self, record_id: int, play_duration: int) -> None:
        """覆盖更新播放记录的播放时长（同时刷新 update_time）"""
        self.db.execute(text("""
            UPDATE music_record SET play_duration = :play_duration, update_time = NOW()
            WHERE id = :record_id
        """), {"record_id": record_id, "play_duration": play_duration})

"""点赞（收藏的音乐）仓储：点赞 / 取消点赞 / 点赞列表 / 是否已点赞。

music_like 单表读写用 ORM；点赞列表要关联 music 表（多表查询）→ 原生 SQL。"""
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.logger import logger

from music.models.music_model import MusicLikeModel
from music.repositories.music_mapper import music_to_dict


class MusicLikeRepository:
    """点赞（收藏的音乐）仓储：点赞 / 取消点赞 / 点赞列表 / 是否已点赞。"""

    def __init__(self, db: Session):
        self.db = db

    def insert_music_like(
        self,
        music_id: int,
        user_id: str
    ) -> Optional[int]:
        """
        添加音乐红心收藏

        如果已存在收藏记录，则不重复插入

        Args:
            music_id: 音乐ID
            user_id: 用户ID

        Returns:
            Optional[int]: 新增记录ID，如果已存在则返回0，失败返回None
        """
        try:
            # 检查是否已收藏
            existing = self.db.query(MusicLikeModel).filter(
                MusicLikeModel.music_id == music_id,
                MusicLikeModel.user_id == user_id
            ).first()

            if existing:
                logger.info(f"用户 {user_id} 已收藏音乐 {music_id}，无需重复添加")
                return 0  # 已存在

            # 插入新记录
            db_like = MusicLikeModel(
                music_id=music_id,
                user_id=user_id
            )

            self.db.add(db_like)
            self.db.commit()
            self.db.refresh(db_like)

            logger.info(f"用户 {user_id} 收藏音乐 {music_id} 成功，记录ID: {db_like.id}")
            return db_like.id

        except Exception as e:
            self.db.rollback()
            logger.error(f"添加音乐收藏失败: {str(e)}", exc_info=True)
            return None

    def check_music_like_exists(self, music_id: int, user_id: str) -> bool:
        """检查用户是否已收藏该音乐"""
        try:
            existing = self.db.query(MusicLikeModel).filter(
                MusicLikeModel.music_id == music_id,
                MusicLikeModel.user_id == user_id
            ).first()

            return existing is not None

        except Exception as e:
            logger.error(f"检查音乐收藏状态失败: {str(e)}", exc_info=True)
            return False

    def delete_music_like(
        self,
        music_id: int,
        user_id: str
    ) -> bool:
        """
        取消音乐红心收藏

        Args:
            music_id: 音乐ID
            user_id: 用户ID

        Returns:
            bool: 是否删除成功
        """
        try:
            # 查询记录
            existing = self.db.query(MusicLikeModel).filter(
                MusicLikeModel.music_id == music_id,
                MusicLikeModel.user_id == user_id
            ).first()

            if not existing:
                logger.info(f"用户 {user_id} 未收藏音乐 {music_id}，无需取消")
                return False

            # 删除记录
            self.db.delete(existing)
            self.db.commit()

            logger.info(f"用户 {user_id} 取消收藏音乐 {music_id} 成功")
            return True

        except Exception as e:
            self.db.rollback()
            logger.error(f"取消音乐收藏失败: {str(e)}", exc_info=True)
            return False

    def get_music_like_list(
        self,
        user_id: str,
        page_num: int = 1,
        page_size: int = 20
    ) -> Tuple[List[Dict[str, Any]], int]:
        """获取用户收藏（点赞）的音乐列表：music_like JOIN music（多表查询 → 原生 SQL），按收藏时间倒序。

        Args:
            user_id: 用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            offset = (page_num - 1) * page_size

            total = self.db.execute(
                text("SELECT COUNT(*) FROM music_like WHERE user_id = :user_id"),
                {"user_id": user_id},
            ).scalar() or 0

            if total == 0:
                return [], 0

            rows = self.db.execute(
                text("""
                    SELECT m.*
                    FROM music m
                    JOIN music_like ml ON m.id = ml.music_id
                    WHERE ml.user_id = :user_id
                    ORDER BY ml.create_time DESC
                    LIMIT :offset, :page_size
                """),
                {"user_id": user_id, "offset": offset, "page_size": page_size},
            ).mappings().all()

            music_list = []
            for row in rows:
                music_dict = music_to_dict(row)
                music_dict["is_like"] = 1  # 收藏的音乐默认 is_like = 1（已收藏）
                music_list.append(music_dict)

            return music_list, total

        except Exception as e:
            logger.error(f"获取用户收藏音乐列表失败: {str(e)}", exc_info=True)
            return [], 0

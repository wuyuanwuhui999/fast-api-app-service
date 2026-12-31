"""收藏歌手仓储：收藏歌手列表 + 收藏/取消收藏 + 歌手/收藏关系校验。

收藏歌手列表要关联 music_authors（多表查询）→ 原生 SQL；其余单表读写用 ORM。"""
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.logger import logger

from music.models.music_author import MusicAuthorModel
from music.models.music_author_like import MusicAuthorLikeModel


class MusicAuthorFavoriteRepository:
    """收藏歌手仓储：收藏歌手列表 + 收藏/取消收藏 + 歌手/收藏关系校验。"""

    def __init__(self, db: Session):
        self.db = db

    def get_favorite_authors_by_user_id(
            self,
            user_id: str
    ) -> List[Dict[str, Any]]:
        """根据用户ID获取用户喜欢的歌手列表（多表查询 → 原生 SQL：music_author_like JOIN music_authors）。

        按收藏时间倒序，只返回已发布（is_publish = 1）的歌手。

        Args:
            user_id: 当前用户ID

        Returns:
            List[Dict[str, Any]]: 歌手列表（包含歌手详情）
        """
        try:
            rows = self.db.execute(
                text("""
                    SELECT ma.*
                    FROM music_authors ma
                    INNER JOIN music_author_like mal ON ma.author_id = mal.author_id
                    WHERE mal.user_id = :user_id AND ma.is_publish = 1
                    ORDER BY mal.create_time DESC
                """),
                {"user_id": user_id},
            ).mappings().all()

            return [dict(row) for row in rows]

        except Exception as e:
            logger.error(f"获取用户喜欢的歌手列表失败: {str(e)}", exc_info=True)
            return []

    def insert_favorite_author(
            self,
            user_id: str,
            author_id: int
    ) -> bool:
        """
        添加喜欢的歌手

        检查是否已存在，如果不存在则插入新记录

        Args:
            user_id: 当前用户ID
            author_id: 歌手ID（关联 music_authors 表的 author_id 字段）

        Returns:
            bool: 是否添加成功（True=成功，False=失败或已存在）
        """
        try:
            # 检查是否已存在
            existing = self.db.query(MusicAuthorLikeModel).filter(
                MusicAuthorLikeModel.user_id == user_id,
                MusicAuthorLikeModel.author_id == author_id
            ).first()

            if existing:
                logger.info(f"用户 {user_id} 已喜欢歌手 {author_id}，无需重复添加")
                return False

            # 检查歌手是否存在
            author = self.db.query(MusicAuthorModel).filter(
                MusicAuthorModel.author_id == author_id,
                MusicAuthorModel.is_publish == 1
            ).first()

            if not author:
                logger.warning(f"歌手不存在: author_id={author_id}")
                return False

            # 插入新记录
            new_like = MusicAuthorLikeModel(
                author_id=author_id,
                user_id=user_id,
                create_time=datetime.now()
            )

            self.db.add(new_like)
            self.db.commit()

            logger.info(f"用户 {user_id} 添加喜欢的歌手成功: author_id={author_id}")
            return True

        except Exception as e:
            self.db.rollback()
            logger.error(f"添加喜欢的歌手失败: {str(e)}", exc_info=True)
            return False

    def delete_favorite_author(
            self,
            user_id: str,
            author_id: int
    ) -> bool:
        """
        删除喜欢的歌手

        Args:
            user_id: 当前用户ID
            author_id: 歌手ID（关联 music_authors 表的 author_id 字段）

        Returns:
            bool: 是否删除成功（True=成功，False=失败或不存在）
        """
        try:
            # 查询记录
            existing = self.db.query(MusicAuthorLikeModel).filter(
                MusicAuthorLikeModel.user_id == user_id,
                MusicAuthorLikeModel.author_id == author_id
            ).first()

            if not existing:
                logger.info(f"用户 {user_id} 未喜欢歌手 {author_id}，无需删除")
                return False

            # 删除记录
            self.db.delete(existing)
            self.db.commit()

            logger.info(f"用户 {user_id} 删除喜欢的歌手成功: author_id={author_id}")
            return True

        except Exception as e:
            self.db.rollback()
            logger.error(f"删除喜欢的歌手失败: {str(e)}", exc_info=True)
            return False

    def check_author_exists(self, author_id: int) -> bool:
        """
        检查歌手是否存在且已发布

        Args:
            author_id: 歌手ID

        Returns:
            bool: 是否存在
        """
        try:
            author = self.db.query(MusicAuthorModel).filter(
                MusicAuthorModel.author_id == author_id,
                MusicAuthorModel.is_publish == 1
            ).first()

            return author is not None

        except Exception as e:
            logger.error(f"检查歌手是否存在失败: {str(e)}", exc_info=True)
            return False

    def check_favorite_exists(self, user_id: str, author_id: int) -> bool:
        """
        检查用户是否已喜欢该歌手

        Args:
            user_id: 用户ID
            author_id: 歌手ID

        Returns:
            bool: 是否已喜欢
        """
        try:
            existing = self.db.query(MusicAuthorLikeModel).filter(
                MusicAuthorLikeModel.user_id == user_id,
                MusicAuthorLikeModel.author_id == author_id
            ).first()

            return existing is not None

        except Exception as e:
            logger.error(f"检查喜欢状态失败: {str(e)}", exc_info=True)
            return False

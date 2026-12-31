"""收藏夹仓储：收藏夹目录 CRUD + 目录内歌曲 + 音乐是否被收藏。

封面取该收藏夹里最近收藏的一首歌的 cover；目录列表/收藏夹歌曲列表为多表查询（原生 SQL），其余单表走 ORM。"""
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.logger import logger

from music.models.music_favorite_directory import MusicFavoriteDirectoryModel
from music.models.music_favorite_list import MusicFavoriteListModel
from music.repositories.music_mapper import music_to_dict
from music.schemas.music_favorite_schema import MusicFavoriteDirectorySchema


class MusicFavoriteDirectoryRepository:
    """收藏夹仓储：收藏夹目录 CRUD + 目录内歌曲 + 音乐是否被收藏。"""

    def __init__(self, db: Session):
        self.db = db

    def get_favorite_directory_list(
        self,
        user_id: str,
        music_id: Optional[int] = None
    ) -> List[MusicFavoriteDirectorySchema]:
        """
        获取用户的所有音乐收藏夹列表

        查询当前用户的所有收藏夹，统计每个收藏夹中的音乐总数，
        检查指定音乐是否在各收藏夹中，获取每个收藏夹的封面图

        Args:
            user_id: 用户ID
            music_id: 要检查的音乐ID

        Returns:
            List[MusicFavoriteDirectorySchema]: 收藏夹列表
        """
        try:
            # ==================== 使用原生SQL实现复杂查询 ====================
            # 为了确保与需求中的SQL逻辑完全一致，使用原生SQL

            sql = """
                SELECT
                    t8.id,
                    t8.name,
                    t8.create_time,
                    t8.update_time,
                    t8.total,
                    t8.checked,
                    t10.cover
                FROM (
                    SELECT
                        t1.id,
                        t1.name,
                        t1.create_time,
                        t1.update_time,
                        COUNT(t2.favorite_id) AS total,
                        (CASE WHEN t3.music_id IS NOT NULL THEN 1 ELSE 0 END) AS checked
                    FROM music_favorite_directory t1
                    LEFT JOIN music_favorite_list t2 ON t1.id = t2.favorite_id
                    LEFT JOIN music_favorite_list t3 ON t1.id = t3.favorite_id AND t3.music_id = :music_id
                    WHERE t1.user_id = :user_id
                    GROUP BY t1.id
                    ORDER BY t1.create_time DESC
                ) t8
                LEFT JOIN (
                    SELECT t6.favorite_id, t7.music_id
                    FROM (
                        SELECT MAX(id) AS id, favorite_id
                        FROM music_favorite_list
                        WHERE favorite_id IN (
                            SELECT id FROM music_favorite_directory WHERE user_id = :user_id
                        )
                        GROUP BY favorite_id
                    ) t6
                    LEFT JOIN music_favorite_list t7 ON t6.id = t7.id
                ) t9 ON t8.id = t9.favorite_id
                LEFT JOIN music t10 ON t9.music_id = t10.id
                ORDER BY t8.create_time DESC
            """

            result = self.db.execute(
                text(sql),
                {"user_id": user_id, "music_id": music_id}
            )

            rows = result.fetchall()

            # 构建返回数据
            directory_list = []
            for row in rows:
                directory = MusicFavoriteDirectorySchema(
                    id=row[0],
                    name=row[1],
                    createTime=row[2],
                    updateTime=row[3],
                    total=int(row[4]) if row[4] is not None else 0,
                    checked=int(row[5]) if row[5] is not None else 0,
                    cover=row[6]
                )
                directory_list.append(directory)

            return directory_list

        except Exception as e:
            logger.error(f"获取收藏夹列表失败: {str(e)}", exc_info=True)
            return []

    def create_favorite_directory(
        self,
        user_id: str,
        name: str
    ) -> Optional[MusicFavoriteDirectorySchema]:
        """
        创建音乐收藏夹

        Args:
            user_id: 用户ID
            name: 收藏夹名称

        Returns:
            Optional[MusicFavoriteDirectorySchema]: 创建的收藏夹
        """
        try:
            # 检查是否已存在同名收藏夹
            existing = self.db.query(MusicFavoriteDirectoryModel).filter(
                MusicFavoriteDirectoryModel.user_id == user_id,
                MusicFavoriteDirectoryModel.name == name
            ).first()

            if existing:
                logger.warning(f"用户 {user_id} 已存在同名收藏夹: {name}")
                return None

            db_directory = MusicFavoriteDirectoryModel(
                user_id=user_id,
                name=name
            )

            self.db.add(db_directory)
            self.db.commit()
            self.db.refresh(db_directory)

            return MusicFavoriteDirectorySchema(
                id=db_directory.id,
                name=db_directory.name,
                total=0,
                checked=0,
                cover=None,
                createTime=db_directory.create_time,
                updateTime=db_directory.update_time
            )

        except Exception as e:
            self.db.rollback()
            logger.error(f"创建收藏夹失败: {str(e)}", exc_info=True)
            return None

    def delete_favorite_directory(
        self,
        user_id: str,
        directory_id: int
    ) -> bool:
        """
        删除音乐收藏夹（同时删除收藏夹中的所有音乐关联）

        Args:
            user_id: 用户ID
            directory_id: 收藏夹ID

        Returns:
            bool: 是否删除成功
        """
        try:
            # 检查收藏夹是否存在且属于当前用户
            directory = self.db.query(MusicFavoriteDirectoryModel).filter(
                MusicFavoriteDirectoryModel.id == directory_id,
                MusicFavoriteDirectoryModel.user_id == user_id
            ).first()

            if not directory:
                return False

            # 删除收藏夹中的所有音乐关联
            self.db.query(MusicFavoriteListModel).filter(
                MusicFavoriteListModel.favorite_id == directory_id
            ).delete()

            # 删除收藏夹
            self.db.delete(directory)
            self.db.commit()

            return True

        except Exception as e:
            self.db.rollback()
            logger.error(f"删除收藏夹失败: {str(e)}", exc_info=True)
            return False

    def get_music_list_by_favorite_id(
        self,
        user_id: str,
        favorite_id: int,
        page_num: int = 1,
        page_size: int = 20
    ) -> Tuple[List[Dict[str, Any]], int]:
        """根据收藏夹ID获取音乐列表（多表查询 → 原生 SQL）。

        先验证收藏夹属于当前用户，再关联 music 表（按收藏时间倒序），并带出当前用户点赞状态 is_like。

        Args:
            user_id: 用户ID
            favorite_id: 收藏夹ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            offset = (page_num - 1) * page_size

            # ==================== 验证收藏夹属于当前用户 + 总数 ====================
            total = self.db.execute(
                text("""
                    SELECT COUNT(*)
                    FROM music_favorite_list mfl
                    JOIN music_favorite_directory mfd ON mfd.id = mfl.favorite_id
                    WHERE mfl.favorite_id = :favorite_id AND mfd.user_id = :user_id
                """),
                {"favorite_id": favorite_id, "user_id": user_id},
            ).scalar() or 0

            if total == 0:
                return [], 0

            # ==================== 查询音乐列表（含点赞状态） ====================
            rows = self.db.execute(
                text("""
                    SELECT m.*,
                           (CASE WHEN ml.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like
                    FROM music m
                    JOIN music_favorite_list mfl ON m.id = mfl.music_id
                    LEFT JOIN (
                        SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                    ) ml ON ml.music_id = m.id
                    WHERE mfl.favorite_id = :favorite_id
                    ORDER BY mfl.update_time DESC
                    LIMIT :offset, :page_size
                """),
                {"user_id": user_id, "favorite_id": favorite_id, "offset": offset, "page_size": page_size},
            ).mappings().all()

            music_list = []
            for row in rows:
                music_dict = music_to_dict(row)
                music_dict["is_like"] = int(row["is_like"] or 0)
                music_list.append(music_dict)

            return music_list, total

        except Exception as e:
            logger.error(f"获取收藏夹音乐列表失败: {str(e)}", exc_info=True)
            return [], 0

    def update_favorite_directory(
        self,
        user_id: str,
        favorite_id: int,
        new_name: str
    ) -> bool:
        """
        更新收藏夹名称

        Args:
            user_id: 用户ID
            favorite_id: 收藏夹ID
            new_name: 新的收藏夹名称

        Returns:
            bool: 是否更新成功
        """
        try:
            result = self.db.query(MusicFavoriteDirectoryModel).filter(
                MusicFavoriteDirectoryModel.id == favorite_id,
                MusicFavoriteDirectoryModel.user_id == user_id
            ).update(
                {MusicFavoriteDirectoryModel.name: new_name},
                synchronize_session=False
            )

            self.db.commit()
            return result > 0

        except Exception as e:
            self.db.rollback()
            logger.error(f"更新收藏夹名称失败: {str(e)}", exc_info=True)
            return False

    def is_music_favorite(
        self,
        user_id: str,
        music_id: int
    ) -> int:
        """查询音乐是否已被当前用户收藏（在任意收藏夹中）——多表查询，原生 SQL。

        Args:
            user_id: 用户ID
            music_id: 音乐ID

        Returns:
            int: 收藏数量
        """
        try:
            count = self.db.execute(
                text("""
                    SELECT COUNT(*)
                    FROM music_favorite_list mfl
                    JOIN music_favorite_directory mfd ON mfl.favorite_id = mfd.id
                    WHERE mfl.music_id = :music_id AND mfd.user_id = :user_id
                """),
                {"music_id": music_id, "user_id": user_id},
            ).scalar()

            return int(count) if count else 0

        except Exception as e:
            logger.error(f"查询音乐收藏状态失败: {str(e)}", exc_info=True)
            return 0

    def insert_music_favorite(
            self,
            user_id: str,
            music_id: int,
            favorite_ids: List[int]
    ) -> int:
        """
        将音乐添加到收藏夹

        先删除该音乐在所有收藏夹中的记录，再批量插入新的收藏记录

        Args:
            user_id: 用户ID
            music_id: 音乐ID
            favorite_ids: 收藏夹ID列表

        Returns:
            int: 新增的收藏记录数
        """
        try:
            from music.models.music_favorite_list import MusicFavoriteListModel
            from music.models.music_favorite_directory import MusicFavoriteDirectoryModel
            from datetime import datetime

            # ==================== 第一步：删除该音乐在所有收藏夹中的记录 ====================
            # 使用 ORM 删除：只删除属于当前用户的收藏夹中的记录
            # 先查询当前用户的所有收藏夹ID
            user_directory_ids = (
                self.db.query(MusicFavoriteDirectoryModel.id)
                .filter(MusicFavoriteDirectoryModel.user_id == user_id)
                .all()
            )
            user_directory_id_list = [row[0] for row in user_directory_ids]

            if user_directory_id_list:
                # 删除该音乐在用户所有收藏夹中的记录
                self.db.query(MusicFavoriteListModel).filter(
                    MusicFavoriteListModel.favorite_id.in_(user_directory_id_list),
                    MusicFavoriteListModel.music_id == music_id
                ).delete(synchronize_session=False)

            # ==================== 第二步：批量插入新的收藏记录 ====================
            if not favorite_ids:
                self.db.commit()
                return 0

            # 去重
            unique_favorite_ids = list(set(favorite_ids))

            # 验证收藏夹是否属于当前用户，获取有效的收藏夹ID列表
            valid_directories = (
                self.db.query(MusicFavoriteDirectoryModel.id)
                .filter(
                    MusicFavoriteDirectoryModel.user_id == user_id,
                    MusicFavoriteDirectoryModel.id.in_(unique_favorite_ids)
                )
                .all()
            )

            valid_ids = [row[0] for row in valid_directories]

            if not valid_ids:
                self.db.commit()
                return 0

            # 批量插入
            now = datetime.now()
            insert_count = 0
            new_records = []

            # 查询已存在的记录（防止并发重复）
            existing_records = (
                self.db.query(MusicFavoriteListModel.favorite_id)
                .filter(
                    MusicFavoriteListModel.favorite_id.in_(valid_ids),
                    MusicFavoriteListModel.music_id == music_id
                )
                .all()
            )
            existing_ids = {row[0] for row in existing_records}

            for fav_id in valid_ids:
                if fav_id not in existing_ids:
                    new_records.append(
                        MusicFavoriteListModel(
                            favorite_id=fav_id,
                            music_id=music_id,
                            create_time=now,
                            update_time=now
                        )
                    )
                    insert_count += 1

            if new_records:
                self.db.add_all(new_records)
                self.db.commit()

            return insert_count

        except Exception as e:
            self.db.rollback()
            logger.error(f"添加音乐到收藏夹失败: {str(e)}", exc_info=True)
            return 0

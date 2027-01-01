"""基础曲库仓储：歌曲查询 / 分类 / 歌手歌单 / 推荐 / 详情 / 收藏歌手分类。

按业务域拆分后的总览（与 Spring 的 Mapper 分层对应，规则见 docs/api/music.md）：
    music_repository.py                     基础曲库（本文件）
    music_favorite_directory_repository.py  收藏夹 + 收藏夹里的歌曲
    music_like_repository.py                点赞（收藏音乐）
    music_record_repository.py              播放记录
    music_play_stat_repository.py           播放统计 4 张表的 UPSERT 自增
    music_author_favorite_repository.py     收藏歌手
    music_search_repository.py              搜索（关键词 / SQL 条件 / 多条件）
    music_search_sql_repository.py          智能搜索 SQL 缓存（music_search_sql 表）

SQL 规范：多表查询（JOIN / 子查询 / 聚合）用原生 SQL；简单单表增删改查用 ORM。"""
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import asc, desc, text
from sqlalchemy.orm import Session
from fastapi.logger import logger

from music.models.music_category import MusicCategoryModel
from music.models.music_model import MusicLikeModel, MusicModel
from music.repositories.music_mapper import music_to_dict
from music.schemas.music_author_category_schema import MusicAuthorCategorySchema


class MusicRepository:
    """基础曲库仓储：歌曲查询 / 分类 / 歌手歌单 / 推荐 / 详情 / 收藏歌手分类。"""

    def __init__(self, db: Session):
        self.db = db

    def get_keyword_music(self, user_id: str) -> Optional[Dict[str, Any]]:
        """搜索框推荐的一首音乐：按 is_hot 降序取第一条（含当前用户点赞状态 is_like）。

        多表查询（music LEFT JOIN music_like）→ 原生 SQL。
        """
        try:
            row = self.db.execute(
                text("""
                    SELECT m.*,
                           (CASE WHEN ml.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like
                    FROM music m
                    LEFT JOIN (
                        -- music_like 历史上出现过同一 (music_id,user_id) 重复行，用 DISTINCT 子查询避免扇出
                        SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                    ) ml ON ml.music_id = m.id
                    ORDER BY m.is_hot DESC
                    LIMIT 1
                """),
                {"user_id": user_id},
            ).mappings().first()

            if not row:
                return None

            music_dict = music_to_dict(row)
            music_dict["is_like"] = int(row["is_like"] or 0)  # 点赞状态：1-已点赞，0-未点赞
            music_dict["times"] = 0  # 播放次数，暂未实现
            return music_dict

        except Exception as e:
            logger.error(f"获取推荐音乐失败: {str(e)}", exc_info=True)
            return None

    def get_music_category_list(self) -> List[Dict[str, Any]]:
        """
        获取音乐分类列表（music_category 表）

        Returns:
            List[Dict[str, Any]]: 分类列表（id/img/category/classify/...）
        """
        try:
            results = (
                self.db.query(MusicCategoryModel)
                # 排除「专题歌曲」分类（该分类走专题页，不在分类列表里展示）
                .filter(MusicCategoryModel.classify != '专题歌曲')
                .order_by(MusicCategoryModel.id.asc())
                .all()
            )

            return [
                {
                    "id": item.id,
                    "img": item.img,
                    "category": item.category,
                    "classify": item.classify,
                    "create_time": item.create_time,
                    "update_time": item.update_time
                }
                for item in results
            ]

        except Exception as e:
            logger.error(f"获取音乐分类列表失败: {str(e)}", exc_info=True)
            return []

    def get_music_list_by_category_id(
            self,
            category_id: int,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        根据分类ID分页查询音乐列表，并获取当前用户的点赞状态

        从 music_category_relation 表按 category_id 取出 music_id，再关联 music 表查音乐详情，
        并 LEFT JOIN music_like 得到当前用户的点赞状态（is_like）。

        Args:
            category_id: 分类ID
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            offset = (page_num - 1) * page_size

            # ==================== 查询总数 ====================
            total = self.db.execute(
                text("""
                    SELECT COUNT(*)
                    FROM music_category_relation t1
                    JOIN music t2 ON t1.music_id = t2.id
                    WHERE t1.category_id = :category_id AND t2.local_play_url IS NOT NULL
                """),
                {"category_id": category_id}
            ).scalar() or 0

            if total == 0:
                return [], 0

            # ==================== 查询音乐列表 ====================
            # 先按「播放量降序 + 上架时间升序」切页，再关联点赞表（与 Spring 项目 getMusicListByCategoryId 一致）
            #   music_play_stat.music_id 对应 music.id；没有统计行的歌曲按 0 次播放处理
            rows = self.db.execute(
                text("""
                    SELECT t3.*,
                           (CASE WHEN t4.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like
                    FROM (
                        -- 把分类关系上的 category_id 一起带出来，前端播放时回传给 insertMusicRecord
                        SELECT t2.*, t1.category_id
                        FROM music_category_relation t1
                        JOIN music t2 ON t1.music_id = t2.id
                        LEFT JOIN music_play_stat ps ON ps.music_id = t2.id
                        WHERE t1.category_id = :category_id AND t2.local_play_url IS NOT NULL
                        ORDER BY IFNULL(ps.play_count, 0) DESC, t2.create_time DESC
                        LIMIT :offset, :page_size
                    ) t3
                    LEFT JOIN (
                        -- 用 DISTINCT 子查询兜底：music_like 历史上出现过同一 (music_id,user_id) 重复行，
                        -- 直接 LEFT JOIN 会把同一首歌扇出成多行（列表里出现重复歌曲）
                        SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                    ) t4 ON t3.id = t4.music_id
                    LEFT JOIN music_play_stat ps2 ON ps2.music_id = t3.id
                    WHERE t3.id IS NOT NULL
                    ORDER BY IFNULL(ps2.play_count, 0) DESC, t3.create_time ASC
                """),
                {"category_id": category_id, "offset": offset, "page_size": page_size, "user_id": user_id}
            ).mappings().all()

            return [dict(row) for row in rows], total

        except Exception as e:
            logger.error(f"根据分类ID查询音乐列表失败: {str(e)}", exc_info=True)
            return [], 0

    def get_author_list_by_category_id(
            self,
            category_id: int,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        根据分类ID分页查询歌手列表，并获取每个歌手的歌曲数量和当前用户的点赞状态

        SQL 与 Spring 项目 music/src/main/resources/mapper/MusicMapper.xml 的
        getMusicAuthorListByCategoryId 保持一致：
        1. 歌手子查询只按 category_id 过滤（**不额外过滤 is_publish**）——
           music_authors 里存在 is_publish 为 NULL 的歌剧（如 category_id=0 的周杰伦），
           加了 is_publish = 1 会把这类歌手漏掉；
        2. 歌曲数量用 LEFT JOIN music 统计 COUNT(t2.author_id)，**不按 music.is_publish 过滤**；
        3. 点赞状态 LEFT JOIN music_author_like，关联条件是 **t3.author_id = t1.author_id**（不是歌手主键 id）+ user_id。

        Args:
            category_id: 分类ID
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (歌手列表, 总记录数)
        """
        try:

            offset = (page_num - 1) * page_size

            # ==================== 查询总数（对应 Spring getMusicAuthorTotal）====================
            if category_id is None:
                total = self.db.execute(text("SELECT COUNT(*) FROM music_authors")).scalar() or 0
            else:
                total = self.db.execute(
                    text("SELECT COUNT(*) FROM music_authors WHERE category_id = :category_id"),
                    {"category_id": category_id}
                ).scalar() or 0

            if total == 0:
                return [], 0

            # ==================== 主查询：歌手列表 + 歌曲数量 + 点赞状态 ====================
            params: Dict[str, Any] = {"offset": offset, "page_size": page_size, "user_id": user_id}
            author_where = ""
            if category_id is not None:
                params["category_id"] = category_id
                author_where = "WHERE category_id = :category_id"

            sql = text(f"""
                SELECT
                    t1.id,
                    t1.author_id,
                    t1.author_name,
                    t1.category_id,
                    t1.is_publish,
                    t1.avatar,
                    t1.type,
                    t1.country,
                    t1.birthday,
                    t1.identity,
                    t1.`rank`,
                    t1.create_time,
                    t1.update_time,
                    COUNT(t2.author_id) AS total,
                    (CASE WHEN t3.author_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like
                FROM (
                    SELECT * FROM music_authors
                    {author_where}
                    ORDER BY `rank` DESC
                    LIMIT :offset, :page_size
                ) t1
                LEFT JOIN music_author_like t3 ON t3.author_id = t1.author_id AND t3.user_id = :user_id
                LEFT JOIN music t2 ON t1.author_id = t2.author_id
                GROUP BY t2.author_id, t1.id
                ORDER BY t1.`rank` DESC
            """)

            rows = self.db.execute(sql, params).mappings().all()
            author_list = [dict(row) for row in rows]

            return author_list, total

        except Exception as e:
            logger.error(f"根据分类ID查询歌手列表失败: {str(e)}", exc_info=True)
            return [], 0

    def get_music_list_by_author_id(
            self,
            author_id: str,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> Tuple[List[Dict[str, Any]], int]:
        """根据歌手ID分页查询音乐列表，并获取当前用户的点赞状态。

        多表查询（music LEFT JOIN music_like）→ 原生 SQL：
            排序与 Spring 一致：is_hot 降序（NULL 当 0）→ create_time 降序。

        Args:
            author_id: 歌手ID（对应 music 表的 author_id 字段）
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            offset = (page_num - 1) * page_size

            total = self.db.execute(
                text("SELECT COUNT(*) FROM music WHERE author_id = :author_id AND is_publish = 1"),
                {"author_id": author_id},
            ).scalar() or 0

            if total == 0:
                return [], 0

            rows = self.db.execute(
                text("""
                    SELECT m.*,
                           (CASE WHEN ml.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like
                    FROM music m
                    LEFT JOIN (
                        SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                    ) ml ON ml.music_id = m.id
                    WHERE m.author_id = :author_id AND m.is_publish = 1
                    ORDER BY IFNULL(m.is_hot, 0) DESC, m.create_time DESC
                    LIMIT :offset, :page_size
                """),
                {"user_id": user_id, "author_id": author_id, "offset": offset, "page_size": page_size},
            ).mappings().all()

            music_list = []
            for row in rows:
                music_dict = music_to_dict(row)
                music_dict["is_like"] = int(row["is_like"] or 0)  # 点赞状态：1-已点赞，0-未点赞
                music_dict["times"] = 0  # 播放次数，暂未实现
                music_list.append(music_dict)

            return music_list, total

        except Exception as e:
            logger.error(f"根据歌手ID查询音乐列表失败: {str(e)}", exc_info=True)
            return [], 0

    def get_recommend_music(self, user_id: str, page_num: int = 1,
                            page_size: int = 10) -> Tuple[List[Dict[str, Any]], int]:
        """猜你喜欢（播放热度榜）：从 music_play_stat 取 musicId，关联 music 表取歌曲，按 play_count 降序分页。

        - 排序：music_play_stat.play_count DESC，并列时按 music.create_time ASC、music.id ASC（防翻页重复）
        - 总数：同一个 JOIN 的 COUNT(*)，接口返回在 total 字段
        - is_like：当前用户是否点赞（music_like，按 user_id 去重子查询，防止重复行扇出）

        Args:
            user_id: 当前用户ID（算 is_like 用）
            page_num: 页码，从 1 开始
            page_size: 每页数量

        Returns:
            (音乐列表, 总数)
        """
        try:
            offset = max(page_num - 1, 0) * page_size
            rows = self.db.execute(text("""
                SELECT
                    t1.*,
                    (CASE WHEN t3.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like
                FROM music_play_stat t2
                INNER JOIN music t1 ON t1.id = t2.music_id
                LEFT JOIN (
                    SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                ) t3 ON t1.id = t3.music_id
                ORDER BY t2.play_count DESC, t1.create_time ASC, t1.id ASC
                LIMIT :offset, :page_size
            """), {"user_id": user_id, "offset": offset, "page_size": page_size}).mappings().all()
            music_list = [dict(r) for r in rows]

            total = self.db.execute(text("""
                SELECT COUNT(*)
                FROM music_play_stat t2
                INNER JOIN music t1 ON t1.id = t2.music_id
            """)).scalar() or 0
            return music_list, int(total)

        except Exception as e:
            logger.error(f"猜你喜欢（播放热度榜）查询失败: {str(e)}", exc_info=True)
            return [], 0

    def get_music_detail(self, music_id: int, user_id: str) -> Optional[Dict[str, Any]]:
        """按歌曲 id 查询歌曲详情（含当前用户点赞状态）。

        播放地址不在列表里下发，统一由详情接口返回，服务层再按会员身份做掩码
        （need_vip=1 且非会员 -> local_play_url 换成 local_preview_url）。
        """
        try:
            music_obj = self.db.query(MusicModel).filter(MusicModel.id == music_id).first()
            if music_obj is None:
                return None
            detail = music_to_dict(music_obj)
            detail["is_like"] = 1 if self.db.query(MusicLikeModel).filter(
                MusicLikeModel.music_id == music_id,
                MusicLikeModel.user_id == user_id
            ).first() else 0
            return detail
        except Exception as e:
            logger.error(f"查询歌曲详情失败: {str(e)}", exc_info=True)
            return None

    def check_music_exists(self, music_id: int) -> bool:
        """检查音乐是否存在"""
        try:
            music = self.db.query(MusicModel).filter(
                MusicModel.id == music_id,
                MusicModel.is_publish == 1
            ).first()

            return music is not None

        except Exception as e:
            logger.error(f"检查音乐是否存在失败: {str(e)}", exc_info=True)
            return False

    def get_author_category_list(self) -> List[MusicAuthorCategorySchema]:
        """
        获取所有可用的歌手分类列表

        查询条件：disabled = 0（未禁用）
        排序规则：按 rank 降序排列

        Returns:
            List[MusicAuthorCategorySchema]: 歌手分类列表
        """
        try:
            from music.models.music_author_category import MusicAuthorCategoryModel

            results = (
                self.db.query(MusicAuthorCategoryModel)
                .filter(MusicAuthorCategoryModel.disabled == 0)
                .order_by(desc(MusicAuthorCategoryModel.rank))
                .all()
            )

            return [MusicAuthorCategorySchema.model_validate(item) for item in results]

        except Exception as e:
            logger.error(f"获取歌手分类列表失败: {str(e)}", exc_info=True)
            return []

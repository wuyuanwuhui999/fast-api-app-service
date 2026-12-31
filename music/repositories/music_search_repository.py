"""搜索仓储：关键词搜索（normal）/ 大模型 SQL 条件搜索（smart）/ 多条件查询。

列表都是多表查询（music + music_like / music_play_stat，或 build_music_*_sql 动态 WHERE）→ 原生 SQL。"""
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi.logger import logger

from music.models.music_model import MusicLikeModel, MusicModel
from music.repositories.music_mapper import music_to_dict


class MusicSearchRepository:
    """搜索仓储：关键词搜索（normal）/ 大模型 SQL 条件搜索（smart）/ 多条件查询。"""

    def __init__(self, db: Session):
        self.db = db

    def search_music_by_keyword(
        self,
        keyword: str,
        user_id: str,
        page_num: int = 1,
        page_size: int = 20
    ) -> Tuple[List[Dict[str, Any]], int]:
        """根据关键词搜索音乐（多表查询 → 原生 SQL）。

        在 song_name、author_name、album_name 三个字段上模糊匹配；
        LEFT JOIN music_like 带出收藏状态 is_favorite，LEFT JOIN music_play_stat 按播放量降序。

        Args:
            keyword: 搜索关键词
            user_id: 当前用户ID（用于判断收藏状态）
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            offset = (page_num - 1) * page_size
            params = {
                "keyword": f"%{keyword}%",
                "user_id": user_id,
                "offset": offset,
                "page_size": page_size,
            }
            like_cond = ("(m.song_name LIKE :keyword OR m.author_name LIKE :keyword "
                         "OR m.album_name LIKE :keyword)")

            # ==================== 总数 ====================
            total = self.db.execute(
                text(f"SELECT COUNT(*) FROM music m WHERE {like_cond}"),
                params,
            ).scalar() or 0

            if total == 0:
                return [], 0

            # ==================== 查询音乐列表（含收藏状态） ====================
            # 排序：播放量降序 → music.create_time 升序 → id 升序兜底（避免并列值导致翻页重复/漏数据）
            rows = self.db.execute(
                text(f"""
                    SELECT m.*,
                           (CASE WHEN ml.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_favorite
                    FROM music m
                    LEFT JOIN (
                        SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                    ) ml ON ml.music_id = m.id
                    LEFT JOIN music_play_stat ps ON ps.music_id = m.id
                    WHERE {like_cond}
                    ORDER BY IFNULL(ps.play_count, 0) DESC, m.create_time ASC, m.id ASC
                    LIMIT :offset, :page_size
                """),
                params,
            ).mappings().all()

            music_list = []
            for row in rows:
                music_dict = music_to_dict(row)
                music_dict["is_favorite"] = int(row["is_favorite"] or 0)
                music_list.append(music_dict)

            return music_list, total

        except Exception as e:
            logger.error(f"搜索音乐失败: {str(e)}", exc_info=True)
            return [], 0

    def search_music_by_condition(
            self,
            condition: str,
            keyword: str,
            user_id: str,
            page_num: int = 1,
            page_size: int = 20
    ) -> Tuple[List[Dict[str, Any]], int]:
        """智能搜索：按大模型生成的 WHERE 条件分页查询。

        步骤：先用 COUNT 拿 total，再按「播放量降序 + create_time 升序」取当页 id，
        最后按 id 取完整音乐信息 + 收藏状态，返回结构与普通搜索完全一致。

        Args:
            condition: 大模型生成的 WHERE 条件（已通过 validate_sql_condition 校验）
            keyword: 搜索关键词（绑定到 :keyword 占位符）
            user_id: 当前用户ID（绑定到 :user_id，用于收藏/点赞状态）
            page_num: 页码
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            from common.services.music_sql_builder import build_music_count_sql, build_music_page_sql

            offset = (page_num - 1) * page_size
            params = {
                "keyword": f"%{keyword}%",
                "user_id": user_id,
                "limit": page_size,
                "offset": offset,
            }

            total = self.db.execute(text(build_music_count_sql(condition)), params).scalar() or 0
            if total == 0:
                return [], 0

            rows = self.db.execute(text(build_music_page_sql(condition)), params).mappings().all()
            ids = [row["id"] for row in rows]
            if not ids:
                return [], total

            # 当前用户对这些歌的收藏状态（一次查出，避免逐条查询）
            favorite_ids = {
                r[0] for r in self.db.query(MusicLikeModel.music_id).filter(
                    MusicLikeModel.user_id == user_id,
                    MusicLikeModel.music_id.in_(ids)
                ).all()
            }

            music_objs = self.db.query(MusicModel).filter(MusicModel.id.in_(ids)).all()
            by_id = {m.id: m for m in music_objs}

            music_list: List[Dict[str, Any]] = []
            for music_id in ids:  # 保持 SQL 里的排序
                music_obj = by_id.get(music_id)
                if music_obj is None:
                    continue
                music_dict = music_to_dict(music_obj)
                music_dict["is_favorite"] = 1 if music_id in favorite_ids else 0
                music_list.append(music_dict)

            return music_list, total
        except Exception as e:
            logger.error(f"智能搜索查询失败: {str(e)}", exc_info=True)
            raise

    def query_music_by_conditions(
        self,
        user_id: str,
        song_name: Optional[str] = None,
        author_name: Optional[str] = None,
        album_name: Optional[str] = None,
        language: Optional[str] = None,
        publish_start: Optional[datetime] = None,
        label: Optional[str] = None,
        page_num: int = 1,
        page_size: int = 20
    ) -> Tuple[List[Dict[str, Any]], int]:
        """多条件查询音乐列表（多表查询 → 原生 SQL：music LEFT JOIN music_like 带出收藏状态）。

        支持按歌曲名、歌手名、专辑名、语言、发布日期起始、标签组合查询，按 update_time 倒序分页。

        Args:
            user_id: 当前用户ID（用于判断收藏状态）
            song_name: 歌曲名称（模糊匹配）
            author_name: 歌手名称（模糊匹配）
            album_name: 专辑名称（模糊匹配）
            language: 语言（精确匹配）
            publish_start: 发布日期起始（>=）
            label: 标签（模糊匹配）
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            Tuple[List[Dict[str, Any]], int]: (音乐列表, 总记录数)
        """
        try:
            offset = (page_num - 1) * page_size

            # ==================== 动态拼装 WHERE 条件（值全部走绑定参数） ====================
            conditions: List[str] = []
            params: Dict[str, Any] = {"user_id": user_id, "offset": offset, "page_size": page_size}

            if song_name and song_name.strip():
                conditions.append("m.song_name LIKE :song_name")
                params["song_name"] = f"%{song_name.strip()}%"
            if author_name and author_name.strip():
                conditions.append("m.author_name LIKE :author_name")
                params["author_name"] = f"%{author_name.strip()}%"
            if album_name and album_name.strip():
                conditions.append("m.album_name LIKE :album_name")
                params["album_name"] = f"%{album_name.strip()}%"
            if language and language.strip():
                conditions.append("m.language = :language")
                params["language"] = language.strip()
            if publish_start:
                conditions.append("m.publish_date >= :publish_start")
                params["publish_start"] = publish_start
            if label and label.strip():
                conditions.append("m.label LIKE :label")
                params["label"] = f"%{label.strip()}%"

            where_sql = (" WHERE " + " AND ".join(conditions)) if conditions else ""

            # ==================== 总数 ====================
            total = self.db.execute(
                text("SELECT COUNT(*) FROM music m" + where_sql), params
            ).scalar() or 0

            if total == 0:
                return [], 0

            # ==================== 查询音乐列表（含收藏状态） ====================
            rows = self.db.execute(
                text("""
                    SELECT m.*,
                           (CASE WHEN ml.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_favorite
                    FROM music m
                    LEFT JOIN (
                        SELECT DISTINCT music_id FROM music_like WHERE user_id = :user_id
                    ) ml ON ml.music_id = m.id
                """ + where_sql + """
                    ORDER BY m.update_time DESC
                    LIMIT :offset, :page_size
                """),
                params,
            ).mappings().all()

            music_list = []
            for row in rows:
                music_dict = music_to_dict(row)
                music_dict["is_favorite"] = int(row["is_favorite"] or 0)
                music_list.append(music_dict)

            return music_list, total

        except Exception as e:
            logger.error(f"多条件查询音乐失败: {str(e)}", exc_info=True)
            return [], 0

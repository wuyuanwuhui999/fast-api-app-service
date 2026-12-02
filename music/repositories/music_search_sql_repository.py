"""music_search_sql（智能搜索 SQL 缓存）的读写 —— 以 keyword 为键。"""
import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class MusicSearchSqlRepository:
    """智能搜索 SQL 缓存：按 (keyword, user_id) 读取/覆盖/删除。"""

    def __init__(self, db: Session):
        self.db = db

    def get_by_keyword(self, keyword: str, user_id: str) -> Optional[Any]:
        """按关键词 + userId 取缓存（找不到返回 None）"""
        try:
            from music.models.music_search_sql import MusicSearchSqlModel
            return self.db.query(MusicSearchSqlModel).filter(
                MusicSearchSqlModel.keyword == keyword,
                MusicSearchSqlModel.user_id == user_id
            ).first()
        except Exception as e:
            logger.error(f"[MusicSearchSql] 查询失败: {str(e)}", exc_info=True)
            return None

    def upsert(self, keyword: str, user_id: str, model_id: Optional[str], sql_condition: str,
               search_keyword: Optional[str] = None, search_type: Optional[str] = None,
               explanation: Optional[str] = None, full_sql: Optional[str] = None) -> bool:
        """写入/覆盖缓存（同一 keyword + userId 只保留一条）"""
        try:
            from music.models.music_search_sql import MusicSearchSqlModel

            row = self.get_by_keyword(keyword, user_id)
            if row is None:
                row = MusicSearchSqlModel(
                    user_id=user_id,
                    keyword=keyword[:500],
                    model_id=model_id,
                    sql_condition=sql_condition,
                    full_sql=full_sql,
                    search_keyword=(search_keyword or "")[:255],
                    search_type=(search_type or "")[:32],
                    explanation=(explanation or "")[:500],
                    create_time=datetime.now(),
                    update_time=datetime.now(),
                )
                self.db.add(row)
            else:
                row.model_id = model_id
                row.sql_condition = sql_condition
                row.full_sql = full_sql
                row.search_keyword = (search_keyword or "")[:255]
                row.search_type = (search_type or "")[:32]
                row.explanation = (explanation or "")[:500]
                row.update_time = datetime.now()

            self.db.commit()
            return True
        except Exception as e:
            logger.error(f"[MusicSearchSql] 写入失败: {str(e)}", exc_info=True)
            self.db.rollback()
            return False

    def delete_by_keyword(self, keyword: str, user_id: str) -> bool:
        """删除缓存（SQL 执行失败时调用，下次重新生成）"""
        try:
            from music.models.music_search_sql import MusicSearchSqlModel
            self.db.query(MusicSearchSqlModel).filter(
                MusicSearchSqlModel.keyword == keyword,
                MusicSearchSqlModel.user_id == user_id
            ).delete()
            self.db.commit()
            return True
        except Exception as e:
            logger.error(f"[MusicSearchSql] 删除失败: {str(e)}", exc_info=True)
            self.db.rollback()
            return False

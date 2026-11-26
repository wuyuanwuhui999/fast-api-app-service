"""智能搜索的 SQL 缓存表模型：同一个 searchId 只让大模型生成一次 SQL。

表结构（见 play.sql / music_search_sql 建表语句）：
- 唯一索引 (search_id, user_id)：保证同一用户同一 searchId 只有一条
- 查询/复用一律带 user_id，防止跨用户复用别人生成的 SQL
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint

from common.config.common_database import Base


class MusicSearchSqlModel(Base):
    """智能搜索 SQL 缓存"""

    __tablename__ = "music_search_sql"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    search_id = Column(String(64), nullable=False, comment="搜索会话ID（前端生成，与 agent 的 chatId 对齐）")
    user_id = Column(String(64), nullable=False, comment="用户ID")
    keyword = Column(String(500), nullable=False, comment="生成 SQL 时的搜索关键词")
    model_id = Column(String(64), nullable=True, comment="生成 SQL 使用的大模型ID")
    sql_condition = Column(Text, nullable=False, comment="大模型生成的 WHERE 条件")
    search_keyword = Column(String(255), nullable=True, comment="大模型提取的关键词")
    search_type = Column(String(32), nullable=True, comment="大模型判定的搜索类型")
    explanation = Column(String(500), nullable=True, comment="大模型给出的意图说明")
    create_time = Column(DateTime, default=datetime.now, comment="创建时间")
    update_time = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间")

    __table_args__ = (
        UniqueConstraint("search_id", "user_id", name="uk_search_user"),
        {"comment": "智能搜索SQL缓存表"},
    )

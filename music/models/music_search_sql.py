"""智能搜索的 SQL 缓存表模型：同一个关键词只让大模型生成一次 SQL。

分页加载时按 keyword（+ user_id）取已生成的 WHERE 条件，然后在外面套 LIMIT/OFFSET，
所以同一关键词翻多少页都不需要再调大模型。

表结构（见 play.sql）：
- 唯一索引 (keyword[255], user_id)：同一用户同一关键词只保留一条
- 查询/复用一律带 user_id，防止跨用户复用别人生成的 SQL
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint

from common.config.common_database import Base


class MusicSearchSqlModel(Base):
    """智能搜索 SQL 缓存（按关键词）"""

    __tablename__ = "music_search_sql"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    user_id = Column(String(64), nullable=False, comment="用户ID")
    keyword = Column(String(500), nullable=False, comment="搜索关键词（命中后直接复用其 sql_condition）")
    model_id = Column(String(64), nullable=True, comment="生成 SQL 使用的大模型ID")
    sql_condition = Column(Text, nullable=False, comment="大模型生成的 WHERE 条件（执行时由 music_sql_builder 拼装）")
    full_sql = Column(Text, nullable=True,
                      comment="写缓存时拼装出的完整 SQL（SELECT/JOIN/WHERE/ORDER，不含 LIMIT，分页由服务端追加）")
    search_keyword = Column(String(255), nullable=True, comment="大模型提取的关键词")
    search_type = Column(String(32), nullable=True, comment="大模型判定的搜索类型")
    explanation = Column(String(500), nullable=True, comment="大模型给出的意图说明")
    create_time = Column(DateTime, default=datetime.now, comment="创建时间")
    update_time = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间")

    __table_args__ = (
        UniqueConstraint("keyword", "user_id", name="uk_keyword_user"),
        {"comment": "智能搜索SQL缓存表"},
    )

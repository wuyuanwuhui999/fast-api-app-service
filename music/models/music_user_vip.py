"""用户会员表模型（music_user_vip）：一人一条，是否会员只看 expire_time > now()。

表结构见 play.sql：
  music_user_vip(id, user_id UNIQUE, vip_level, start_time, expire_time,
                 is_forever, last_package_id, last_order_no, create_time, update_time)

判断会员是否有效：
  is_forever = 1  -> 永久有效
  否则          -> expire_time > 当前时间
"""
from sqlalchemy import Column, DateTime, Integer, String, func

from common.config.common_database import Base


class UserMusicVipModel(Base):
    """用户音乐会员表"""
    __tablename__ = "music_user_vip"
    __table_args__ = {
        "comment": "用户会员表（一人一条，是否有效只看 expire_time > now()）",
        "mysql_charset": "utf8mb4",
    }

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    user_id = Column(String(64), nullable=False, unique=True, comment="用户ID（对应 user.id）")
    vip_level = Column(Integer, nullable=False, default=1, server_default="1", comment="会员等级（预留）")
    start_time = Column(DateTime, nullable=False, comment="本段会员起始时间")
    expire_time = Column(DateTime, nullable=False, comment="会员到期时间")
    is_forever = Column(Integer, nullable=False, default=0, server_default="0", comment="是否永久会员：1=是 0=否")
    last_package_id = Column(Integer, nullable=True, comment="最近一次套餐ID")
    last_order_no = Column(String(64), nullable=True, comment="最近一次订单号")
    create_time = Column(DateTime, server_default=func.now(), comment="创建时间")
    update_time = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    def __repr__(self):
        return f"<UserMusicVip(user_id={self.user_id}, expire_time={self.expire_time})>"

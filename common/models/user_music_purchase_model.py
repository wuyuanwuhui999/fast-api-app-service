"""用户已购单曲（user_music_purchase）表模型 —— 权益表，一人一歌一条，永久有效。

表结构（play.sql）：
  user_music_purchase(id, user_id, music_id, order_no, price, create_time)
  UNIQUE KEY uk_user_music (user_id, music_id)

为什么放 common：music 模块（播放权限掩码）、agent 模块（<music> 标签掩码）都要读已购权益，
与 user_vip_model 一样跨模块共享；写操作（下单/支付写权益）在 pay 模块。
"""
from sqlalchemy import Column, DateTime, Integer, Numeric, String, func

from common.config.common_database import Base


class UserMusicPurchaseModel(Base):
    """用户已购单曲（权益表）"""
    __tablename__ = "user_music_purchase"
    __table_args__ = {
        "comment": "用户已购单曲（权益表，一人一歌一条，永久有效）",
        "mysql_charset": "utf8mb4",
    }

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    user_id = Column(String(64), nullable=False, comment="用户ID")
    music_id = Column(Integer, nullable=False, comment="歌曲ID（music.id）")
    order_no = Column(String(64), nullable=False, comment="关联订单号（music_order.order_no）")
    price = Column(Numeric(10, 2), nullable=False, comment="成交价快照（元）")
    create_time = Column(DateTime, server_default=func.now(), comment="购买时间（永久有效）")

    def __repr__(self):
        return f"<UserMusicPurchase(id={self.id}, user_id={self.user_id}, music_id={self.music_id})>"

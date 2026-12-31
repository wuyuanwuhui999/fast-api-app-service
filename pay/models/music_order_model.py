"""单曲订单（music_order）表模型 —— 放在 pay 模块，与 vip_order 同风格。

表结构（play.sql）：
  music_order(id, order_no UNIQUE, user_id, music_id, song_name, author_name, cover,
              price, pay_status, pay_type, pay_time, transaction_id, create_time, update_time)

pay_status：0=待支付 1=已支付 2=已取消 3=已退款（本项目不支持退款，不会出现 3）
"""
from sqlalchemy import Column, DateTime, Integer, Numeric, String, func

from common.config.common_database import Base


class MusicOrderModel(Base):
    """单曲订单表"""
    __tablename__ = "music_order"
    __table_args__ = {
        "comment": "单曲订单表（pay 模块，含歌曲与价格快照）",
        "mysql_charset": "utf8mb4",
    }

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    order_no = Column(String(64), unique=True, nullable=False, comment="订单号（唯一：MO+yyyyMMddHHmmss+4位随机）")
    user_id = Column(String(64), nullable=False, comment="用户ID")
    music_id = Column(Integer, nullable=False, comment="歌曲ID（music.id）")
    song_name = Column(String(255), nullable=False, comment="歌曲名快照")
    author_name = Column(String(255), nullable=True, comment="歌手名快照")
    cover = Column(String(255), nullable=True, comment="封面快照")
    price = Column(Numeric(10, 2), nullable=False, comment="支付金额快照（元）")
    pay_status = Column(Integer, nullable=False, default=0, comment="支付状态：0=待支付 1=已支付 2=已取消 3=已退款")
    pay_type = Column(String(16), nullable=True, comment="支付方式：alipay/wechat/mock")
    pay_time = Column(DateTime, nullable=True, comment="支付时间")
    transaction_id = Column(String(64), nullable=True, comment="第三方交易号")
    create_time = Column(DateTime, server_default=func.now(), comment="创建时间")
    update_time = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    def __repr__(self):
        return f"<MusicOrder(id={self.id}, order_no={self.order_no}, music_id={self.music_id}, pay_status={self.pay_status})>"

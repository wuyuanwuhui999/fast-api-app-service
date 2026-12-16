"""音乐会员订单表模型（music_vip_order）。

表结构见 play.sql：
  music_vip_order(id, order_no UNIQUE, user_id, package_id, package_name, price,
                  duration_days, pay_status, pay_type, pay_time, transaction_id,
                  vip_start_time, vip_expire_time, create_time, update_time)

pay_status：0=待支付 1=已支付 2=已取消 3=已退款（本项目不支持退款，不会出现 3）
"""
from sqlalchemy import Column, DateTime, Integer, Numeric, String, func

from common.config.common_database import Base


class MusicVipOrderModel(Base):
    """音乐会员订单表"""
    __tablename__ = "music_vip_order"
    __table_args__ = {
        "comment": "音乐会员订单表（开通/续费记录，含套餐与价格快照）",
        "mysql_charset": "utf8mb4",
    }

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    order_no = Column(String(64), unique=True, nullable=False, comment="订单号（唯一）")
    user_id = Column(String(64), nullable=False, comment="用户ID")
    package_id = Column(Integer, nullable=False, comment="套餐ID")
    package_name = Column(String(64), nullable=False, comment="套餐名称快照")
    price = Column(Numeric(10, 2), nullable=False, comment="支付金额快照（元）")
    duration_days = Column(Integer, nullable=False, comment="本单增加的会员天数快照")
    pay_status = Column(Integer, nullable=False, default=0, comment="支付状态：0=待支付 1=已支付 2=已取消 3=已退款")
    pay_type = Column(String(16), nullable=True, comment="支付方式：alipay/wechat/mock")
    pay_time = Column(DateTime, nullable=True, comment="支付时间")
    transaction_id = Column(String(64), nullable=True, comment="第三方交易号")
    vip_start_time = Column(DateTime, nullable=True, comment="本单产生的会员起始时间")
    vip_expire_time = Column(DateTime, nullable=True, comment="本单生效后的会员到期时间")
    create_time = Column(DateTime, server_default=func.now(), comment="创建时间")
    update_time = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    def __repr__(self):
        return f"<MusicVipOrder(id={self.id}, order_no={self.order_no}, pay_status={self.pay_status})>"

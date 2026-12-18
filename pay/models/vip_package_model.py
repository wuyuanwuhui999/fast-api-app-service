"""会员套餐表模型（vip_package）：音乐/电影共用的会员套餐。

表结构见 play.sql：
  vip_package(id, name, package_type, price, original_price, duration_days,
              description, benefit, is_recommend, sort, status, create_time, update_time)

package_type：duration=按时长（duration_days 天） / forever=永久
status：1=上架 0=下架
"""
from sqlalchemy import Column, DateTime, Integer, Numeric, String, func

from common.config.common_database import Base


class VipPackageModel(Base):
    """会员套餐表"""
    __tablename__ = "vip_package"
    __table_args__ = {
        "comment": "会员套餐表（音乐/电影共用）",
        "mysql_charset": "utf8mb4",
    }

    id = Column(Integer, primary_key=True, autoincrement=True, comment="主键")
    name = Column(String(64), nullable=False, comment="套餐名称")
    package_type = Column(String(16), nullable=False, default="duration", comment="套餐类型：duration/forever")
    price = Column(Numeric(10, 2), nullable=False, comment="现价（元）")
    original_price = Column(Numeric(10, 2), nullable=True, comment="原价（划线价）")
    duration_days = Column(Integer, nullable=False, default=30, comment="有效天数")
    description = Column(String(255), nullable=True, comment="套餐说明")
    benefit = Column(String(500), nullable=True, comment="权益说明（JSON 数组）")
    is_recommend = Column(Integer, nullable=False, default=0, comment="是否推荐")
    sort = Column(Integer, nullable=False, default=0, comment="排序，越小越靠前")
    status = Column(Integer, nullable=False, default=1, comment="状态：1=上架 0=下架")
    create_time = Column(DateTime, server_default=func.now(), comment="创建时间")
    update_time = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    def __repr__(self):
        return f"<VipPackage(id={self.id}, name={self.name}, price={self.price})>"

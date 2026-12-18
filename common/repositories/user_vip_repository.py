"""用户会员（user_vip）仓储：读会员状态，供各业务模块共用。

- is_vip(user_id)：music 模块判断当前用户能否播完整歌曲用（只读，不依赖 pay 模块）
- get_by_user_id / get_vip_info：pay 模块查询会员情况用
"""
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from common.models.user_vip_model import UserVipModel

logger = logging.getLogger(__name__)


class UserVipRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_user_id(self, user_id: Optional[str]) -> Optional[UserVipModel]:
        """查用户的会员记录（没有记录返回 None）。"""
        if not user_id:
            return None
        try:
            return self.db.query(UserVipModel).filter(
                UserVipModel.user_id == user_id
            ).first()
        except Exception as e:
            logger.error(f"查询用户会员信息失败: {str(e)}", exc_info=True)
            return None

    def get_vip_info(self, user_id: Optional[str], include_package_name: bool = True) -> Optional[Dict[str, Any]]:
        """查用户的会员情况（最近一次）：套餐 + 到期时间 + 是否有效/已过期。

        没有记录时返回 None（调用方给出「非会员」的空结构）。
        返回字段（下划线命名，ResultUtil 会转成驼峰）：
          is_vip / is_expired / is_forever / vip_level / start_time / expire_time /
          package_id / package_name / last_order_no

        include_package_name：只有 pay 模块才需要联表取套餐名；music 模块只判会员时传 False。
        """
        row = self.get_by_user_id(user_id)
        if row is None:
            return None
        try:
            is_forever = 1 if int(getattr(row, "is_forever", 0) or 0) == 1 else 0
            expire_time = getattr(row, "expire_time", None)
            now = datetime.now()
            is_vip = bool(is_forever) or (expire_time is not None and expire_time > now)
            is_expired = (not is_vip) and (expire_time is not None)

            package_name = None
            package_id = getattr(row, "last_package_id", None)
            if include_package_name and package_id:
                try:
                    from pay.models.vip_package_model import VipPackageModel
                    pkg = self.db.query(VipPackageModel).filter(VipPackageModel.id == package_id).first()
                    if pkg is not None:
                        package_name = getattr(pkg, "name", None)
                except Exception as e:
                    logger.warning(f"查询会员套餐名称失败: {str(e)}")

            return {
                "is_vip": is_vip,
                "is_expired": is_expired,
                "is_forever": is_forever,
                "vip_level": getattr(row, "vip_level", None),
                "start_time": getattr(row, "start_time", None),
                "expire_time": expire_time,
                "package_id": package_id,
                "package_name": package_name,
                "last_order_no": getattr(row, "last_order_no", None),
            }
        except Exception as e:
            logger.error(f"查询用户会员信息失败: {str(e)}", exc_info=True)
            return None

    def is_vip(self, user_id: Optional[str]) -> bool:
        """当前用户是否是有效会员。

        规则：is_forever=1 或者 expire_time > 当前时间。
        没记录 / 已过期 / 未登录(user_id 为空) 都算非会员。
        查库异常时按非会员处理（宁可多给试听，也不要把完整地址漏给非会员）。
        """
        row = self.get_by_user_id(user_id)
        if row is None:
            return False
        # getattr 取值：避免 ORM Column 类型注解干扰静态检查，运行时与 row.is_forever 等价
        if getattr(row, "is_forever", 0):
            return True
        expire_time = getattr(row, "expire_time", None)
        if expire_time is None:
            return False
        return bool(expire_time > datetime.now())

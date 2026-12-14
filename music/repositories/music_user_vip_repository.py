"""用户会员（music_user_vip）仓储：只做「当前用户是不是有效会员」这一个判断。"""
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from music.models.music_user_vip import UserMusicVipModel

logger = logging.getLogger(__name__)


class MusicUserVipRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_user_id(self, user_id: Optional[str]) -> Optional[UserMusicVipModel]:
        """查用户的会员记录（没有记录返回 None）。"""
        if not user_id:
            return None
        try:
            return self.db.query(UserMusicVipModel).filter(
                UserMusicVipModel.user_id == user_id
            ).first()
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

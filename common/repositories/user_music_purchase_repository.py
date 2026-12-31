"""用户已购单曲（user_music_purchase）只读仓储 —— 供 music / agent 模块判断"这首歌是否已购买"。

与 user_vip_repository 同风格：只读、不依赖 pay 模块代码。
（购买写入在 pay/repositories/music_purchase_repository.py，下单/支付都在 pay 模块）
"""
import logging
from typing import Any, Dict, Iterable, Optional, Set

from sqlalchemy.orm import Session

from common.models.user_music_purchase_model import UserMusicPurchaseModel

logger = logging.getLogger(__name__)


class UserMusicPurchaseRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_purchase(self, user_id: Optional[str], music_id: int) -> Optional[UserMusicPurchaseModel]:
        """查用户的某首已购单曲（没有记录返回 None）"""
        if not user_id or not music_id:
            return None
        try:
            return self.db.query(UserMusicPurchaseModel).filter(
                UserMusicPurchaseModel.user_id == user_id,
                UserMusicPurchaseModel.music_id == music_id,
            ).first()
        except Exception as e:
            logger.error(f"查询已购单曲失败: {str(e)}", exc_info=True)
            return None

    def is_purchased(self, user_id: Optional[str], music_id: int) -> bool:
        """该用户是否已购买这首单曲（永久有效）"""
        return self.get_purchase(user_id, music_id) is not None

    def get_purchased_music_ids(self, user_id: Optional[str], music_ids: Iterable[Any]) -> Set[int]:
        """批量查已购的歌曲 id（列表/掩码用，一次 SQL；查询失败按"都没买"处理，不泄露完整地址）"""
        ids: Set[int] = set()
        if not user_id:
            return ids
        wanted = []
        for value in music_ids or []:
            try:
                wanted.append(int(value))
            except (TypeError, ValueError):
                continue
        if not wanted:
            return ids
        try:
            rows = self.db.query(UserMusicPurchaseModel.music_id).filter(
                UserMusicPurchaseModel.user_id == user_id,
                UserMusicPurchaseModel.music_id.in_(wanted),
            ).all()
            return {int(r[0]) for r in rows if r and r[0] is not None}
        except Exception as e:
            logger.warning(f"批量查询已购单曲失败，按未购买处理: {str(e)}")
            return ids

    def get_purchase_info(self, user_id: Optional[str], music_id: int) -> Dict[str, Any]:
        """isMusicPurchased 接口用：{is_purchased, order_no, pay_time}"""
        row = self.get_purchase(user_id, music_id)
        if row is None:
            return {"is_purchased": False, "order_no": None, "pay_time": None}
        return {
            "is_purchased": True,
            "order_no": getattr(row, "order_no", None),
            "pay_time": getattr(row, "create_time", None),
        }

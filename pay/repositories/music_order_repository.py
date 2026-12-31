"""单曲订单（music_order）仓储：下单 / 查询 / 支付标记 / 取消 / 列表（单表，ORM）。

支付流程（服务层调用，这里只管读写）：
  1. lock_order(order_no)            SELECT ... FOR UPDATE 锁住订单行，避免并发重复支付
  2. mark_paid(order_no, ...)        UPDATE ... WHERE pay_status = 0 → 返回受影响行数（1=本次首次支付）
  3. （权益写入在 MusicPurchaseRepository.insert_purchase：INSERT IGNORE + 唯一键 (user_id, music_id) 幂等）
  4. commit() / rollback()
"""
import logging
import random
from datetime import datetime
from typing import List, Optional

from sqlalchemy.orm import Session

from pay.models.music_order_model import MusicOrderModel

logger = logging.getLogger(__name__)


class MusicOrderRepository:
    def __init__(self, db: Session):
        self.db = db

    def gen_order_no(self) -> str:
        """单曲订单号：MO + yyyyMMddHHmmss + 4 位随机数（如 MO202612312359590001）"""
        return "MO" + datetime.now().strftime("%Y%m%d%H%M%S") + f"{random.randint(0, 9999):04d}"

    def create_order(self, user_id: str, music_id: int, song_name: str,
                     author_name: Optional[str], cover: Optional[str], price) -> MusicOrderModel:
        """创建待支付单曲订单（歌曲名 / 歌手 / 封面 / 价格都是下单时的快照）。"""
        order = MusicOrderModel(
            order_no=self.gen_order_no(),
            user_id=user_id,
            music_id=music_id,
            song_name=(song_name or "")[:255],
            author_name=(author_name or None) and str(author_name)[:255],
            cover=(cover or None) and str(cover)[:255],
            price=price,
            pay_status=0,
        )
        self.db.add(order)
        self.db.commit()
        self.db.refresh(order)
        return order

    def get_order(self, order_no: str) -> Optional[MusicOrderModel]:
        if not order_no:
            return None
        return self.db.query(MusicOrderModel).filter(
            MusicOrderModel.order_no == order_no
        ).first()

    def get_pending_order(self, user_id: str, music_id: int) -> Optional[MusicOrderModel]:
        """同一用户 + 同一首歌的待支付订单（有则不允许再下单）"""
        return self.db.query(MusicOrderModel).filter(
            MusicOrderModel.user_id == user_id,
            MusicOrderModel.music_id == music_id,
            MusicOrderModel.pay_status == 0,
        ).order_by(MusicOrderModel.id.desc()).first()

    def lock_order(self, order_no: str) -> Optional[MusicOrderModel]:
        """锁住订单行（SELECT ... FOR UPDATE），避免并发支付重复写权益"""
        return self.db.query(MusicOrderModel).filter(
            MusicOrderModel.order_no == order_no
        ).with_for_update().first()

    def mark_paid(self, order_no: str, pay_type: str, transaction_id: str) -> int:
        """把订单从「待支付」改为「已支付」；返回受影响行数（0 说明已被别的请求支付过）"""
        return self.db.query(MusicOrderModel).filter(
            MusicOrderModel.order_no == order_no,
            MusicOrderModel.pay_status == 0,
        ).update(
            {
                MusicOrderModel.pay_status: 1,
                MusicOrderModel.pay_type: pay_type,
                MusicOrderModel.pay_time: datetime.now(),
                MusicOrderModel.transaction_id: transaction_id,
            },
            synchronize_session=False,
        )

    def cancel_order(self, order_no: str, user_id: str) -> int:
        """把待支付订单改为「已取消」（已支付/已取消的不会改）；返回受影响行数"""
        return self.db.query(MusicOrderModel).filter(
            MusicOrderModel.order_no == order_no,
            MusicOrderModel.user_id == user_id,
            MusicOrderModel.pay_status == 0,
        ).update(
            {
                MusicOrderModel.pay_status: 2,
            },
            synchronize_session=False,
        )

    def list_orders(self, user_id: str, pay_status: Optional[int], offset: int, limit: int) -> List[MusicOrderModel]:
        """我的单曲订单列表（pay_status 为空查全部），按下单时间倒序"""
        query = self.db.query(MusicOrderModel).filter(MusicOrderModel.user_id == user_id)
        if pay_status is not None:
            query = query.filter(MusicOrderModel.pay_status == pay_status)
        return query.order_by(MusicOrderModel.id.desc()).offset(offset).limit(limit).all()

    def count_orders(self, user_id: str, pay_status: Optional[int] = None) -> int:
        query = self.db.query(MusicOrderModel.id).filter(MusicOrderModel.user_id == user_id)
        if pay_status is not None:
            query = query.filter(MusicOrderModel.pay_status == pay_status)
        return int(query.count() or 0)

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()

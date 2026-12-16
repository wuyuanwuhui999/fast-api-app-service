"""会员订单（music_vip_order）仓储 + 会员开通/续费事务操作。

支付开通的流程（服务层调用，这里只管读写）：
  1. lock_user_vip(user_id)             FOR UPDATE 锁住该用户的会员行，算新的到期时间
  2. mark_paid(order_no, ...)           UPDATE ... WHERE pay_status = 0 → 返回受影响行数（1=本次首次支付）
  3. upsert_user_vip(...)               写入新的到期时间 / 最近套餐 / 最近订单
  4. set_order_vip_times(...)           回填订单的 vip_start_time / vip_expire_time
  5. commit() / rollback()

续费规则：base = max(now(), 当前 expire_time)，new_expire = base + duration_days。
（未过期 -> 在原到期时间上累加；已过期 -> 从现在开始算）
"""
import logging
import random
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from music.models.music_user_vip import UserMusicVipModel
from music.models.music_vip_order import MusicVipOrderModel

logger = logging.getLogger(__name__)


class MusicVipOrderRepository:
    def __init__(self, db: Session):
        self.db = db

    # ---------------- 订单 ----------------
    def gen_order_no(self) -> str:
        """订单号：VIP + yyyyMMddHHmmss + 4 位随机数（如 VIP202612142219580001）"""
        return "VIP" + datetime.now().strftime("%Y%m%d%H%M%S") + f"{random.randint(0, 9999):04d}"

    def create_order(self, user_id: str, package) -> MusicVipOrderModel:
        """创建待支付订单（套餐名/价格/天数都是下单时的快照）。"""
        order = MusicVipOrderModel(
            order_no=self.gen_order_no(),
            user_id=user_id,
            package_id=package.id,
            package_name=package.name,
            price=package.price,
            duration_days=getattr(package, "duration_days", 0) or 0,
            pay_status=0,
        )
        self.db.add(order)
        self.db.commit()
        self.db.refresh(order)
        return order

    def get_order(self, order_no: str) -> Optional[MusicVipOrderModel]:
        if not order_no:
            return None
        return self.db.query(MusicVipOrderModel).filter(
            MusicVipOrderModel.order_no == order_no
        ).first()

    def lock_user_vip(self, user_id: str) -> Optional[UserMusicVipModel]:
        """锁住该用户的会员行（SELECT ... FOR UPDATE），避免并发支付重复叠加天数。"""
        return self.db.query(UserMusicVipModel).filter(
            UserMusicVipModel.user_id == user_id
        ).with_for_update().first()

    def mark_paid(self, order_no: str, pay_type: str, transaction_id: str) -> int:
        """把订单从「待支付」改为「已支付」；返回受影响行数（0 说明已被别的请求支付过）。"""
        return self.db.query(MusicVipOrderModel).filter(
            MusicVipOrderModel.order_no == order_no,
            MusicVipOrderModel.pay_status == 0,
        ).update(
            {
                MusicVipOrderModel.pay_status: 1,
                MusicVipOrderModel.pay_type: pay_type,
                MusicVipOrderModel.pay_time: datetime.now(),
                MusicVipOrderModel.transaction_id: transaction_id,
            },
            synchronize_session=False,
        )

    def set_order_vip_times(self, order_no: str, vip_start_time: datetime, vip_expire_time: datetime) -> None:
        self.db.query(MusicVipOrderModel).filter(
            MusicVipOrderModel.order_no == order_no
        ).update(
            {
                MusicVipOrderModel.vip_start_time: vip_start_time,
                MusicVipOrderModel.vip_expire_time: vip_expire_time,
            },
            synchronize_session=False,
        )

    # ---------------- 用户会员 ----------------
    def upsert_user_vip(self, user_id: str, start_time: datetime, expire_time: datetime,
                        is_forever: int, package_id: int, order_no: str,
                        exist: Optional[UserMusicVipModel] = None) -> None:
        """写入用户会员（没有记录就新增，有记录就更新）。

        start_time 只在首次开通时写入；续费保持原来的 start_time。
        """
        if exist is None:
            self.db.add(UserMusicVipModel(
                user_id=user_id,
                vip_level=1,
                start_time=start_time,
                expire_time=expire_time,
                is_forever=is_forever,
                last_package_id=package_id,
                last_order_no=order_no,
            ))
        else:
            exist.expire_time = expire_time
            exist.is_forever = is_forever
            exist.last_package_id = package_id
            exist.last_order_no = order_no

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()

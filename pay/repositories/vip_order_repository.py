"""会员订单（vip_order）仓储 + 会员开通/续费事务操作（音乐、电影共用）。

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

from common.models.user_vip_model import UserVipModel
from pay.models.vip_order_model import VipOrderModel

logger = logging.getLogger(__name__)


class VipOrderRepository:
    def __init__(self, db: Session):
        self.db = db

    # ---------------- 订单 ----------------
    def gen_order_no(self) -> str:
        """订单号：VIP + yyyyMMddHHmmss + 4 位随机数（如 VIP202612142219580001）"""
        return "VIP" + datetime.now().strftime("%Y%m%d%H%M%S") + f"{random.randint(0, 9999):04d}"

    def create_order(self, user_id: str, package) -> VipOrderModel:
        """创建待支付订单（套餐名/价格/天数都是下单时的快照）。"""
        order = VipOrderModel(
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

    def get_order(self, order_no: str) -> Optional[VipOrderModel]:
        if not order_no:
            return None
        return self.db.query(VipOrderModel).filter(
            VipOrderModel.order_no == order_no
        ).first()

    def get_pending_order(self, user_id: str) -> Optional[VipOrderModel]:
        """当前用户最近的待支付会员订单（vip_order.pay_status = 0）；没有返回 None。"""
        if not user_id:
            return None
        return self.db.query(VipOrderModel).filter(
            VipOrderModel.user_id == user_id,
            VipOrderModel.pay_status == 0,
        ).order_by(VipOrderModel.id.desc()).first()

    def cancel_order(self, order_no: str, user_id: str) -> int:
        """把待支付会员订单改为「已取消」（已支付/已取消的不动）；返回受影响行数。"""
        return self.db.query(VipOrderModel).filter(
            VipOrderModel.order_no == order_no,
            VipOrderModel.user_id == user_id,
            VipOrderModel.pay_status == 0,
        ).update({VipOrderModel.pay_status: 2}, synchronize_session=False)

    def lock_user_vip(self, user_id: str) -> Optional[UserVipModel]:
        """锁住该用户的会员行（SELECT ... FOR UPDATE），避免并发支付重复叠加天数。"""
        return self.db.query(UserVipModel).filter(
            UserVipModel.user_id == user_id
        ).with_for_update().first()

    def mark_paid(self, order_no: str, pay_type: str, transaction_id: str) -> int:
        """把订单从「待支付」改为「已支付」；返回受影响行数（0 说明已被别的请求支付过）。"""
        return self.db.query(VipOrderModel).filter(
            VipOrderModel.order_no == order_no,
            VipOrderModel.pay_status == 0,
        ).update(
            {
                VipOrderModel.pay_status: 1,
                VipOrderModel.pay_type: pay_type,
                VipOrderModel.pay_time: datetime.now(),
                VipOrderModel.transaction_id: transaction_id,
            },
            synchronize_session=False,
        )

    def set_order_vip_times(self, order_no: str, vip_start_time: datetime, vip_expire_time: datetime) -> None:
        self.db.query(VipOrderModel).filter(
            VipOrderModel.order_no == order_no
        ).update(
            {
                VipOrderModel.vip_start_time: vip_start_time,
                VipOrderModel.vip_expire_time: vip_expire_time,
            },
            synchronize_session=False,
        )

    # ---------------- 用户会员 ----------------
    def upsert_user_vip(self, user_id: str, start_time: datetime, expire_time: datetime,
                        is_forever: int, package_id: int, order_no: str,
                        exist: Optional[UserVipModel] = None) -> None:
        """写入用户会员（没有记录就新增，有记录就更新）。

        start_time 只在首次开通时写入；续费保持原来的 start_time。
        """
        if exist is None:
            self.db.add(UserVipModel(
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

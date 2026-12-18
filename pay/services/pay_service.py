"""会员服务（pay 模块）：会员套餐、用户会员情况、下单、mock 支付、开通/续费。

会员是音乐、电影等业务共用的：套餐表 vip_package、订单表 vip_order、用户会员表 user_vip。
"""
import logging
from datetime import datetime, timedelta
from typing import Any, Dict

from fastapi import Depends
from sqlalchemy.orm import Session

from common.config.common_database import get_db
from common.utils.result_util import ResultEntity, ResultUtil
from common.repositories.user_vip_repository import UserVipRepository
from pay.repositories.vip_order_repository import VipOrderRepository
from pay.repositories.vip_package_repository import VipPackageRepository

logger = logging.getLogger(__name__)


class PayService:
    """会员服务业务逻辑层"""

    def __init__(self, db: Session = Depends(get_db)):
        self.db = db
        self.vip_repository = UserVipRepository(db)
        self.vip_package_repository = VipPackageRepository(db)
        self.vip_order_repository = VipOrderRepository(db)

    async def get_vip_package_list(self) -> ResultEntity:
        """查询会员套餐列表（vip_package，只返回上架 status=1 的，按 sort 升序）。

        benefit 是 JSON 数组字符串，仓储层已解析成数组返回。
        """
        packages = self.vip_package_repository.get_vip_package_list()
        return ResultUtil.success(data=packages, total=len(packages))

    # ---------- 会员：下单 / 支付（mock） ----------
    @staticmethod
    def _vip_order_payload(order, vip_info) -> Dict[str, Any]:
        """下单/支付接口的统一返回体（订单快照 + 当前会员状态）。"""
        info = vip_info or {}
        return {
            "order_no": getattr(order, "order_no", None),
            "pay_status": getattr(order, "pay_status", None),
            "pay_type": getattr(order, "pay_type", None),
            "pay_time": getattr(order, "pay_time", None),
            "price": float(order.price) if getattr(order, "price", None) is not None else None,
            "package_id": getattr(order, "package_id", None),
            "package_name": getattr(order, "package_name", None),
            "duration_days": getattr(order, "duration_days", None),
            "vip_start_time": getattr(order, "vip_start_time", None),
            "vip_expire_time": getattr(order, "vip_expire_time", None),
            "is_vip": info.get("is_vip"),
            "is_expired": info.get("is_expired"),
            "is_forever": info.get("is_forever"),
            "vip_level": info.get("vip_level"),
            "start_time": info.get("start_time"),
            "expire_time": info.get("expire_time"),
            "last_order_no": info.get("last_order_no"),
        }

    async def create_vip_order(self, user_id: str, package_id: int) -> ResultEntity:
        """创建会员订单（待支付）。

        - 只允许购买上架（status=1）的套餐
        - 订单里存套餐名/价格/天数的快照，之后套餐改价不影响历史订单
        - 本接口只下单，不改变会员状态；支付走 payVipOrder
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not package_id or package_id <= 0:
            return ResultUtil.fail(msg="套餐ID不能为空", data=None)

        pkg = self.vip_package_repository.get_package(package_id)
        if pkg is None:
            return ResultUtil.fail(msg="套餐不存在或已下架", data=None)

        try:
            order = self.vip_order_repository.create_order(user_id, pkg)
            vip_info = self.vip_repository.get_vip_info(user_id)
            return ResultUtil.success(data=self._vip_order_payload(order, vip_info))
        except Exception as e:
            logger.error(f"创建会员订单失败: {str(e)}", exc_info=True)
            self.vip_order_repository.rollback()
            return ResultUtil.fail(msg=f"创建会员订单失败: {str(e)}", data=None)

    async def pay_vip_order(self, user_id: str, order_no: str) -> ResultEntity:
        """支付会员订单（mock 支付，直接成功）并开通/续费会员。

        到期时间计算（续费叠加）：
            base       = max(now(), 当前 expire_time)
            new_expire = base + 套餐 duration_days
        即：还没过期 -> 在原到期时间上继续加（剩 10 天 + 月度 30 天 = 剩 40 天）；
            已过期 / 首次购买 -> 从现在开始算。
        永久会员（is_forever=1）或永久套餐 -> 保持永久，不叠加。

        不支持退款（本项目不做退款功能）。
        重复调用是幂等的：订单已支付时直接返回当前状态，不会重复叠加天数。
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not order_no or not order_no.strip():
            return ResultUtil.fail(msg="订单号不能为空", data=None)

        order = self.vip_order_repository.get_order(order_no.strip())
        if order is None or getattr(order, "user_id", None) != user_id:
            return ResultUtil.fail(msg="订单不存在", data=None)

        if getattr(order, "pay_status", 0) == 1:
            vip_info = self.vip_repository.get_vip_info(user_id)
            return ResultUtil.success(data=self._vip_order_payload(order, vip_info),
                                      msg="订单已支付，无需重复支付")
        if getattr(order, "pay_status", 0) != 0:
            return ResultUtil.fail(msg="订单状态不可支付", data=None)

        try:
            now = datetime.now()
            pkg = self.vip_package_repository.get_package(order.package_id, only_on_sale=False)
            is_forever_pkg = pkg is not None and (getattr(pkg, "package_type", None) or "duration") == "forever"

            # 锁住该用户的会员行，避免并发支付重复叠加
            vip = self.vip_order_repository.lock_user_vip(user_id)
            cur_is_forever = vip is not None and int(getattr(vip, "is_forever", 0) or 0) == 1
            cur_expire = getattr(vip, "expire_time", None) if vip is not None else None
            cur_start = getattr(vip, "start_time", None) if vip is not None else None

            if is_forever_pkg or cur_is_forever:
                is_forever = 1
                if cur_is_forever and cur_expire is not None:
                    expire_time = cur_expire
                else:
                    expire_time = datetime(9999, 12, 31, 23, 59, 59)
                vip_start = cur_start or now
                base = vip_start
            else:
                is_forever = 0
                base = cur_expire if (cur_expire is not None and cur_expire > now) else now
                expire_time = base + timedelta(days=int(getattr(order, "duration_days", 0) or 0))
                vip_start = cur_start or now

            # 幂等：只有「待支付 -> 已支付」成功的那一次才继续叠加
            affected = self.vip_order_repository.mark_paid(
                order.order_no, "mock", "MOCK" + now.strftime("%Y%m%d%H%M%S%f")[:-3]
            )
            if affected != 1:
                self.vip_order_repository.rollback()
                fresh = self.vip_order_repository.get_order(order.order_no)
                vip_info = self.vip_repository.get_vip_info(user_id)
                return ResultUtil.success(data=self._vip_order_payload(fresh or order, vip_info),
                                          msg="订单已支付，无需重复支付")

            self.vip_order_repository.upsert_user_vip(
                user_id=user_id, start_time=vip_start, expire_time=expire_time,
                is_forever=is_forever, package_id=order.package_id, order_no=order.order_no, exist=vip
            )
            self.vip_order_repository.set_order_vip_times(order.order_no, base, expire_time)
            self.vip_order_repository.commit()

            fresh = self.vip_order_repository.get_order(order.order_no)
            vip_info = self.vip_repository.get_vip_info(user_id)
            return ResultUtil.success(data=self._vip_order_payload(fresh or order, vip_info),
                                      msg="支付成功，会员已开通")
        except Exception as e:
            logger.error(f"支付会员订单失败: {str(e)}", exc_info=True)
            self.vip_order_repository.rollback()
            return ResultUtil.fail(msg=f"支付会员订单失败: {str(e)}", data=None)

    async def get_user_vip_info(self, user_id: str) -> ResultEntity:
        """查询当前用户最近一次会员情况（套餐 / 到期时间 / 是否有效 / 是否已过期）。

        - 无记录：isVip=false, isExpired=false，其余字段为 null
        - 有效会员：isVip=true, isExpired=false（isForever=1 时 expireTime 为 9999-12-31 23:59:59）
        - 已过期：isVip=false, isExpired=true, expireTime 为过期时间（过期多少天由前端按 expireTime 计算）
        """
        info = self.vip_repository.get_vip_info(user_id)
        if info is None:
            info = {
                "is_vip": False,
                "is_expired": False,
                "is_forever": 0,
                "vip_level": None,
                "start_time": None,
                "expire_time": None,
                "package_id": None,
                "package_name": None,
                "last_order_no": None,
            }
        return ResultUtil.success(data=info)

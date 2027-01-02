"""会员服务（pay 模块）：会员套餐、用户会员情况、下单、mock 支付、开通/续费。

会员是音乐、电影等业务共用的：套餐表 vip_package、订单表 vip_order、用户会员表 user_vip。
"""
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import Depends
from sqlalchemy.orm import Session

from common.config.common_database import get_db
from common.utils.result_util import ResultEntity, ResultUtil
from common.repositories.user_music_purchase_repository import UserMusicPurchaseRepository
from common.repositories.user_vip_repository import UserVipRepository
from pay.repositories.music_order_repository import MusicOrderRepository
from pay.repositories.music_purchase_repository import MusicItemRepository, MusicPurchaseRepository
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
        # 单曲购买（pay 模块）：music_order 订单 + user_music_purchase 权益（永久有效）
        self.music_order_repository = MusicOrderRepository(db)          # music_order 读写
        self.music_purchase_repository = MusicPurchaseRepository(db)    # user_music_purchase 写入 / 已购列表
        self.music_item_repository = MusicItemRepository(db)            # 读 music 表：歌名/歌手/封面/need_vip/price
        self.music_purchase_read_repository = UserMusicPurchaseRepository(db)  # 读已购权益（common 共享仓储）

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

    @staticmethod
    def _vip_order_simple_payload(order) -> Dict[str, Any]:
        """会员订单快照返回体（getPendingVipOrder / cancelVipOrder 用，不含 user_vip 状态）。"""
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
            "create_time": getattr(order, "create_time", None),
        }

    @classmethod
    def _pending_vip_order_payload(cls, pending) -> Dict[str, Any]:
        """待支付会员订单返回体（getPendingVipOrder 的 data）；没有待支付订单时 has_pending_order=False、其余为 null。"""
        if pending is None:
            return {
                "has_pending_order": False,
                "order_no": None,
                "pay_status": None,
                "pay_type": None,
                "pay_time": None,
                "price": None,
                "package_id": None,
                "package_name": None,
                "duration_days": None,
                "vip_start_time": None,
                "vip_expire_time": None,
                "create_time": None,
            }
        data = cls._vip_order_simple_payload(pending)
        data["has_pending_order"] = True
        return data

    async def get_pending_vip_order(self, user_id: str) -> ResultEntity:
        """查询当前用户的待支付会员订单（vip_order.pay_status=0，取最新一笔）。

        会员页 / 下单前判断用：有待支付订单可以引导去支付（payVipOrder）或取消（cancelVipOrder）。
        返回 hasPendingOrder + 订单快照（没有时 hasPendingOrder=false，其余字段为 null）。
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        try:
            pending = self.vip_order_repository.get_pending_order(user_id)
        except Exception as e:
            logger.error(f"查询待支付会员订单失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"查询待支付会员订单失败: {str(e)}", data=None)
        return ResultUtil.success(data=self._pending_vip_order_payload(pending))

    async def cancel_vip_order(self, user_id: str, order_no: str) -> ResultEntity:
        """取消待支付的会员订单（pay_status 0 -> 2）。

        - 只能取消自己的待支付订单；别人的 / 不存在的订单 -> 「订单不存在」
        - 已支付 -> 「订单已支付，无法取消」；已取消 -> 幂等返回 SUCCESS（msg「订单已取消」）
        - 已取消的订单不能再支付（payVipOrder 会提示「订单状态不可支付」）
        - 取消不涉及退款（本来就没支付）；不支持退款
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not order_no or not order_no.strip():
            return ResultUtil.fail(msg="订单号不能为空", data=None)
        order_no = order_no.strip()

        order = self.vip_order_repository.get_order(order_no)
        if order is None or getattr(order, "user_id", None) != user_id:
            return ResultUtil.fail(msg="订单不存在", data=None)
        pay_status = int(getattr(order, "pay_status", 0) or 0)
        if pay_status == 1:
            return ResultUtil.fail(msg="订单已支付，无法取消", data=None)
        if pay_status == 2:
            return ResultUtil.success(data=self._vip_order_simple_payload(order), msg="订单已取消")
        if pay_status != 0:
            return ResultUtil.fail(msg="订单状态不可取消", data=None)

        try:
            affected = self.vip_order_repository.cancel_order(order_no, user_id)
            self.vip_order_repository.commit()
            if affected != 1:
                # 并发：查询后到更新前被支付/取消
                fresh = self.vip_order_repository.get_order(order_no)
                if fresh is not None and int(getattr(fresh, "pay_status", 0) or 0) == 2:
                    return ResultUtil.success(data=self._vip_order_simple_payload(fresh), msg="订单已取消")
                return ResultUtil.fail(msg="订单已支付，无法取消", data=None)
            fresh = self.vip_order_repository.get_order(order_no)
            return ResultUtil.success(data=self._vip_order_simple_payload(fresh or order), msg="订单已取消")
        except Exception as e:
            logger.error(f"取消会员订单失败: {str(e)}", exc_info=True)
            self.vip_order_repository.rollback()
            return ResultUtil.fail(msg=f"取消会员订单失败: {str(e)}", data=None)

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


    # ==================== 单曲购买（music_order 订单 + user_music_purchase 权益，永久有效） ====================

    @staticmethod
    def _music_order_payload(order, is_purchased: Optional[bool] = None) -> Dict[str, Any]:
        """单曲订单的统一返回体（订单快照 + 可选是否已拥有）。"""
        data = {
            "order_no": getattr(order, "order_no", None),
            "pay_status": getattr(order, "pay_status", None),
            "pay_type": getattr(order, "pay_type", None),
            "pay_time": getattr(order, "pay_time", None),
            "price": float(order.price) if getattr(order, "price", None) is not None else None,
            "music_id": getattr(order, "music_id", None),
            "song_name": getattr(order, "song_name", None),
            "author_name": getattr(order, "author_name", None),
            "cover": getattr(order, "cover", None),
            "create_time": getattr(order, "create_time", None),
        }
        if is_purchased is not None:
            data["is_purchased"] = is_purchased
        return data

    async def get_music_sale_info(self, music_id: int) -> ResultEntity:
        """查询单曲售卖信息（agent 确认话术 / 前端购买弹窗用）：歌名、歌手、封面、是否会员专享、单曲价格、能否购买。

        canBuy = need_vip=1 且 price>0（只有会员专享且设了价的歌才允许单曲购买）。
        """
        if not music_id or music_id <= 0:
            return ResultUtil.fail(msg="歌曲ID不能为空", data=None)
        music = self.music_item_repository.get_music(int(music_id))
        if music is None:
            return ResultUtil.fail(msg="歌曲不存在", data=None)
        need_vip = 1 if int(music.get("need_vip") or 0) == 1 else 0
        price = float(music.get("price") or 0)
        return ResultUtil.success(data={
            "music_id": music.get("id"),
            "song_name": music.get("song_name"),
            "author_name": music.get("author_name"),
            "cover": music.get("cover"),
            "need_vip": need_vip,
            "price": price,
            "can_buy": need_vip == 1 and price > 0,
        })

    @classmethod
    def _pending_music_order_payload(cls, pending, music_id: int) -> Dict[str, Any]:
        """待支付单曲订单返回体（getPendingMusicOrder 的 data；createMusicOrder 被待支付订单拦截时也用它）。"""
        if pending is None:
            return {
                "has_pending_order": False,
                "order_no": None,
                "pay_status": None,
                "pay_type": None,
                "pay_time": None,
                "price": None,
                "music_id": music_id,
                "song_name": None,
                "author_name": None,
                "cover": None,
                "create_time": None,
                "is_purchased": False,
            }
        data = cls._music_order_payload(pending, is_purchased=False)
        data["has_pending_order"] = True
        return data

    async def get_pending_music_order(self, user_id: str, music_id: int) -> ResultEntity:
        """查询当前用户某首歌曲的待支付订单（下单前判断 / 引导继续支付用）。

        规则：同一用户同一首歌只允许有一笔待支付订单（music_order.pay_status=0）；
        有待支付订单时 createMusicOrder 会拦截（msg「您有未支付订单（订单号）…」），
        所以前端可以先调本接口：hasPendingOrder=true → 引导去支付（payMusicOrder）或取消（cancelMusicOrder）。

        返回字段（没有待支付订单时 hasPendingOrder=false，其余订单字段为 null）：
          has_pending_order / order_no / pay_status / pay_type / pay_time / price /
          music_id / song_name / author_name / cover / create_time / is_purchased
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not music_id or int(music_id) <= 0:
            return ResultUtil.fail(msg="歌曲ID不能为空", data=None)
        music_id = int(music_id)
        try:
            pending = self.music_order_repository.get_pending_order(user_id, music_id)
        except Exception as e:
            logger.error(f"查询待支付单曲订单失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"查询待支付单曲订单失败: {str(e)}", data=None)
        return ResultUtil.success(data=self._pending_music_order_payload(pending, music_id))

    async def create_music_order(self, user_id: str, music_id: int) -> ResultEntity:
        """创建单曲订单（待支付）。规则：
        - 只有会员专享（need_vip=1）且设了价（music.price>0）的歌可以买；
        - 有效会员不能下单（提示「您已是会员，可直接播放完整版，无需购买」）；
        - 已购（user_music_purchase 有记录）不能再买（提示「您已购买过该单曲，无需重复购买」）；
        - 同一用户同一首歌已有待支付订单时拦截（提示「您有未支付订单（订单号）...」）；
        - 价格/歌名/歌手/封面全部来自 DB（music 表），下单时做快照；
        - 本接口只下单，不改权益；支付走 payMusicOrder。
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not music_id or int(music_id) <= 0:
            return ResultUtil.fail(msg="歌曲ID不能为空", data=None)
        music_id = int(music_id)

        music = self.music_item_repository.get_music(music_id)
        if music is None:
            return ResultUtil.fail(msg="歌曲不存在", data=None)
        need_vip = 1 if int(music.get("need_vip") or 0) == 1 else 0
        price = music.get("price")
        if need_vip != 1:
            return ResultUtil.fail(msg="该歌曲为免费歌曲，无需购买", data=None)
        try:
            if float(price or 0) <= 0:
                return ResultUtil.fail(msg="该歌曲暂不支持单曲购买", data=None)
        except (TypeError, ValueError):
            return ResultUtil.fail(msg="该歌曲暂不支持单曲购买", data=None)

        try:
            is_vip = self.vip_repository.is_vip(user_id)
        except Exception as e:
            logger.warning(f"会员状态查询失败，按非会员处理: {str(e)}")
            is_vip = False
        if is_vip:
            return ResultUtil.fail(msg="您已是会员，可直接播放完整版，无需购买", data=None)

        if self.music_purchase_read_repository.is_purchased(user_id, music_id):
            return ResultUtil.fail(msg="您已购买过该单曲，无需重复购买", data=None)

        pending = self.music_order_repository.get_pending_order(user_id, music_id)
        if pending is not None:
            # 有待支付订单就不能再下单：返回待支付订单信息（orderNo 等），前端可直接引导去支付 / 取消
            return ResultUtil.fail(
                msg=f"您有未支付订单（{pending.order_no}），请先支付或取消后再下单",
                data=self._pending_music_order_payload(pending, music_id),
            )

        try:
            order = self.music_order_repository.create_order(
                user_id=user_id, music_id=music_id, song_name=music.get("song_name") or "",
                author_name=music.get("author_name"), cover=music.get("cover"), price=music.get("price"),
            )
            return ResultUtil.success(data=self._music_order_payload(order, is_purchased=False))
        except Exception as e:
            logger.error(f"创建单曲订单失败: {str(e)}", exc_info=True)
            self.music_order_repository.rollback()
            return ResultUtil.fail(msg=f"创建单曲订单失败: {str(e)}", data=None)

    async def pay_music_order(self, user_id: str, order_no: str) -> ResultEntity:
        """支付单曲订单（mock 直接成功）并写入已购权益（永久有效）。

        - 订单已支付：幂等返回（msg="订单已支付，无需重复支付"）
        - 事务内：FOR UPDATE 锁订单行 → 待支付→已支付（受影响行数=1 才继续）→ INSERT IGNORE 写 user_music_purchase → commit
        - 不支持退款
        """
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not order_no or not order_no.strip():
            return ResultUtil.fail(msg="订单号不能为空", data=None)
        order_no = order_no.strip()

        order = self.music_order_repository.get_order(order_no)
        if order is None or getattr(order, "user_id", None) != user_id:
            return ResultUtil.fail(msg="订单不存在", data=None)
        if int(getattr(order, "pay_status", 0) or 0) == 1:
            return ResultUtil.success(data=self._music_order_payload(order, is_purchased=True),
                                      msg="订单已支付，无需重复支付")
        if int(getattr(order, "pay_status", 0) or 0) != 0:
            return ResultUtil.fail(msg="订单状态不可支付", data=None)

        try:
            now = datetime.now()
            locked = self.music_order_repository.lock_order(order_no)
            if locked is None or getattr(locked, "user_id", None) != user_id:
                self.music_order_repository.rollback()
                return ResultUtil.fail(msg="订单不存在", data=None)
            affected = self.music_order_repository.mark_paid(
                order_no, "mock", "MOCK" + now.strftime("%Y%m%d%H%M%S%f")[:-3]
            )
            if affected != 1:
                self.music_order_repository.rollback()
                fresh = self.music_order_repository.get_order(order_no)
                return ResultUtil.success(data=self._music_order_payload(fresh or order, is_purchased=True),
                                          msg="订单已支付，无需重复支付")

            # 写入已购权益（INSERT IGNORE：唯一键 (user_id, music_id) 兜底，重复支付不会多写）
            self.music_purchase_repository.insert_purchase(
                user_id=user_id, music_id=locked.music_id, order_no=order_no, price=locked.price
            )
            self.music_order_repository.commit()

            fresh = self.music_order_repository.get_order(order_no)
            return ResultUtil.success(data=self._music_order_payload(fresh or order, is_purchased=True),
                                      msg="支付成功，单曲已购买（永久有效）")
        except Exception as e:
            logger.error(f"支付单曲订单失败: {str(e)}", exc_info=True)
            self.music_order_repository.rollback()
            return ResultUtil.fail(msg=f"支付单曲订单失败: {str(e)}", data=None)

    async def cancel_music_order(self, user_id: str, order_no: str) -> ResultEntity:
        """取消待支付的单曲订单（只有待支付能取消；已支付不能取消，已取消幂等返回）"""
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not order_no or not order_no.strip():
            return ResultUtil.fail(msg="订单号不能为空", data=None)
        order_no = order_no.strip()

        order = self.music_order_repository.get_order(order_no)
        if order is None or getattr(order, "user_id", None) != user_id:
            return ResultUtil.fail(msg="订单不存在", data=None)
        status = int(getattr(order, "pay_status", 0) or 0)
        if status == 1:
            return ResultUtil.fail(msg="订单已支付，无法取消", data=None)
        if status == 2:
            return ResultUtil.success(data=self._music_order_payload(order, is_purchased=False), msg="订单已取消")
        if status != 0:
            return ResultUtil.fail(msg="订单状态不可取消", data=None)

        try:
            self.music_order_repository.cancel_order(order_no, user_id)
            self.music_order_repository.commit()
            fresh = self.music_order_repository.get_order(order_no)
            return ResultUtil.success(data=self._music_order_payload(fresh or order, is_purchased=False),
                                      msg="订单已取消")
        except Exception as e:
            logger.error(f"取消单曲订单失败: {str(e)}", exc_info=True)
            self.music_order_repository.rollback()
            return ResultUtil.fail(msg=f"取消单曲订单失败: {str(e)}", data=None)

    async def get_music_order_list(self, user_id: str, page_num: int = 1, page_size: int = 20,
                                   pay_status: Optional[int] = None) -> ResultEntity:
        """我的单曲订单列表（含待支付 / 已支付 / 已取消），按下单时间倒序分页；payStatus 可选过滤。"""
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        page_num = page_num if page_num and page_num >= 1 else 1
        page_size = page_size if page_size and page_size >= 1 else 20
        if page_size > 500:
            page_size = 500
        status = None
        if pay_status is not None and str(pay_status).strip() != "":
            try:
                status = int(pay_status)
            except (TypeError, ValueError):
                return ResultUtil.fail(msg="支付状态参数不合法", data=None)
        offset = (page_num - 1) * page_size
        total = self.music_order_repository.count_orders(user_id, status)
        orders = self.music_order_repository.list_orders(user_id, status, offset, page_size)
        purchased_ids = self.music_purchase_read_repository.get_purchased_music_ids(
            user_id, [o.music_id for o in orders]
        )
        data = [self._music_order_payload(o, is_purchased=(int(o.music_id) in purchased_ids)) for o in orders]
        return ResultUtil.success(data=data, total=total)

    async def get_music_purchase_list(self, user_id: str, page_num: int = 1, page_size: int = 20) -> ResultEntity:
        """我已购的单曲列表（按购买时间倒序分页，永久有效）。返回：musicId / songName / authorName / cover / price / orderNo / payTime"""
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        page_num = page_num if page_num and page_num >= 1 else 1
        page_size = page_size if page_size and page_size >= 1 else 20
        if page_size > 500:
            page_size = 500
        offset = (page_num - 1) * page_size
        total = self.music_purchase_repository.count_purchases(user_id)
        rows = self.music_purchase_repository.list_purchases(user_id, offset, page_size)
        return ResultUtil.success(data=rows, total=total)

    async def is_music_purchased(self, user_id: str, music_id: int) -> ResultEntity:
        """单曲是否已购买（详情页/播放页判断用）：{musicId, isPurchased, orderNo, payTime}"""
        if not user_id:
            return ResultUtil.fail(msg="用户ID不能为空", data=None)
        if not music_id or int(music_id) <= 0:
            return ResultUtil.fail(msg="歌曲ID不能为空", data=None)
        info = self.music_purchase_read_repository.get_purchase_info(user_id, int(music_id))
        return ResultUtil.success(data={
            "music_id": int(music_id),
            "is_purchased": info.get("is_purchased"),
            "order_no": info.get("order_no"),
            "pay_time": info.get("pay_time"),
        })

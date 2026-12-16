import asyncio
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session
from fastapi.logger import logger

from common.config.common_database import get_db, SessionLocal
from common.utils.result_util import ResultEntity, ResultUtil
from music.repositories.music_repository import MusicRepository
from music.schemas.music_favorite_schema import FavoriteDirectoryUpdateSchema
from music.schemas.music_query_schema import MusicQuerySchema
from music.schemas.music_record_schema import InsertMusicRecordSchema
from music.schemas.music_schema import MusicQueryParams
from music.repositories.music_user_vip_repository import MusicUserVipRepository
from music.utils.vip_mask import mask_music_list, mask_music_dict, has_any_vip_song


class MusicService:
    """音乐服务业务逻辑层"""

    def __init__(self, db: Session = Depends(get_db)):
        self.db = db
        self.music_repository = MusicRepository(db)
        # 智能搜索（searchMode=smart）用到的缓存表 / 模型配置
        from music.repositories.music_search_sql_repository import MusicSearchSqlRepository
        from common.repositories.model_config_repository import ModelConfigRepository
        self.search_sql_repository = MusicSearchSqlRepository(db)
        self.model_config_repository = ModelConfigRepository(db)
        self.vip_repository = MusicUserVipRepository(db)
        from music.repositories.music_vip_package_repository import MusicVipPackageRepository
        self.vip_package_repository = MusicVipPackageRepository(db)
        from music.repositories.music_vip_order_repository import MusicVipOrderRepository
        self.vip_order_repository = MusicVipOrderRepository(db)

    # ---------- 播放地址下发规则 ----------
    @staticmethod
    def _strip_play_url(music_list: Any) -> Any:
        """分类列表 / 搜索列表不返回播放地址（local_play_url / play_url）。

        播放地址统一由 getMusicDetail（按歌曲 id + 会员身份）下发，避免列表接口批量带出完整地址。
        """
        if not isinstance(music_list, list):
            return music_list
        for item in music_list:
            if isinstance(item, dict):
                item.pop("local_play_url", None)
                item.pop("play_url", None)
        return music_list

    async def get_vip_package_list(self) -> ResultEntity:
        """查询会员套餐列表（music_vip_package，只返回上架 status=1 的，按 sort 升序）。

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

    async def get_music_detail(self, music_id: int, user_id: str) -> ResultEntity:
        """按歌曲 id 查询歌曲详情（播放地址规则见 vip_mask）。

        - 会员 / 免费歌 -> local_play_url 是完整本地播放地址
        - 非会员 + 会员歌 -> local_play_url 置 null（前端用 local_preview_url 播试听并弹购买提示），is_preview=True
        - play_url（第三方远程地址）不下发
        """
        detail = self.music_repository.get_music_detail(music_id, user_id)
        if detail is None:
            return ResultUtil.fail(None, "歌曲不存在")

        need_vip = 0
        try:
            need_vip = int(detail.get("need_vip") or 0)
        except (TypeError, ValueError):
            need_vip = 0
        if need_vip == 1:
            try:
                is_vip = self.vip_repository.is_vip(user_id)
            except Exception as e:
                logger.warning(f"会员状态查询失败，按非会员屏蔽播放地址: {str(e)}")
                is_vip = False
            if not is_vip:
                mask_music_dict(detail, False)
        return ResultUtil.success(data=detail)

    # ---------- 会员播放地址屏蔽 ----------
    def _mask_vip(self, music_list: Any, user_id: Optional[str]) -> Any:
        """非会员：会员专享歌曲的 local_play_url 置 null（试听地址在 local_preview_url）。

        - 列表里没有 need_vip=1 的歌时直接返回，不查会员表（绝大多数请求零额外开销）
        - 会员用户直接返回
        - 规则见 music/utils/vip_mask.py
        """
        if not music_list:
            return music_list
        if not has_any_vip_song(music_list if isinstance(music_list, list) else [music_list]):
            return music_list
        try:
            is_vip = self.vip_repository.is_vip(user_id)
        except Exception as e:  # 会员校验异常时按非会员处理，避免泄露完整地址
            logger.warning(f"会员状态查询失败，按非会员屏蔽播放地址: {str(e)}")
            is_vip = False
        if is_vip:
            return music_list
        return mask_music_list(music_list, False)

    async def get_keyword_music(
            self,
            user_id: str
    ) -> ResultEntity:
        """
        获取搜索框中推荐的一首音乐（按 is_hot 降序取第一条）

        Args:
            user_id: 当前用户ID

        Returns:
            ResultEntity: 单首音乐数据（含点赞状态）
        """
        try:
            # 查询推荐音乐
            music_data = self.music_repository.get_keyword_music(
                user_id=user_id
            )

            if not music_data:
                return ResultUtil.fail(msg="暂无推荐音乐", data=None)

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=self._mask_vip(music_data, user_id))

        except Exception as e:
            logger.error(f"获取推荐音乐失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取推荐音乐失败: {str(e)}", data=None)

    async def get_recommend_music(
            self,
            music_id: Optional[int],
            author_id: Optional[str],
            user_id: str
    ) -> ResultEntity:
        """
        猜你喜欢：根据 musicId 或 authorId 推荐音乐（前5条）

        Args:
            music_id: 音乐ID（与 author_id 互斥）
            author_id: 歌手ID（与 music_id 互斥）
            user_id: 当前用户ID

        Returns:
            ResultEntity: 音乐列表（含点赞状态）
        """
        try:
            music_list = self.music_repository.get_recommend_music(
                music_id=music_id,
                author_id=author_id,
                user_id=user_id
            )
            return ResultUtil.success(data=self._mask_vip(music_list, user_id), total=len(music_list))

        except Exception as e:
            logger.error(f"猜你喜欢查询失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"猜你喜欢查询失败: {str(e)}", data=None)

    async def get_music_category(self) -> ResultEntity:
        """
        获取音乐分类列表（music_category 表，按 id 升序）

        Returns:
            ResultEntity: 分类列表
        """
        try:
            category_list = self.music_repository.get_music_category_list()

            if not category_list:
                return ResultUtil.success(data=[], total=0, msg="暂无分类数据")

            return ResultUtil.success(data=category_list, total=len(category_list))

        except Exception as e:
            logger.error(f"获取音乐分类失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取音乐分类失败: {str(e)}", data=None)

    async def get_music_list_by_category_id(
            self,
            category_id: int,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> ResultEntity:
        """
        根据分类ID分页查询音乐列表

        Args:
            category_id: 分类ID
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 音乐列表（含点赞状态）
        """
        try:
            # 参数校验
            if category_id is None or category_id <= 0:
                return ResultUtil.fail(msg="分类ID不能为空", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 10
            if page_size > 500:
                page_size = 500

            # 查询音乐列表
            music_list, total = self.music_repository.get_music_list_by_category_id(
                category_id=category_id,
                user_id=user_id,
                page_num=page_num,
                page_size=page_size
            )

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=self._strip_play_url(self._mask_vip(music_list, user_id)), total=total)

        except Exception as e:
            logger.error(f"获取分类音乐列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取分类音乐列表失败: {str(e)}", data=None)

    async def get_author_list_by_category_id(
            self,
            category_id: int,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> ResultEntity:
        """
        根据分类ID分页查询歌手列表

        Args:
            category_id: 分类ID
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 歌手列表（含歌曲数量和点赞状态）
        """
        try:
            # 参数校验
            if category_id is None:
                return ResultUtil.fail(msg="分类ID不能为空", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 10
            if page_size > 500:
                page_size = 500

            # 查询歌手列表
            author_list, total = self.music_repository.get_author_list_by_category_id(
                category_id=category_id,
                user_id=user_id,
                page_num=page_num,
                page_size=page_size
            )

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=author_list, total=total)

        except Exception as e:
            logger.error(f"获取分类歌手列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取分类歌手列表失败: {str(e)}", data=None)

    async def get_music_list_by_author_id(
            self,
            author_id: str,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> ResultEntity:
        """
        根据歌手ID分页查询音乐列表

        Args:
            author_id: 歌手ID
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 音乐列表（含点赞状态）
        """
        try:
            # 参数校验
            if not author_id:
                return ResultUtil.fail(msg="歌手ID不能为空", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 10
            if page_size > 500:
                page_size = 500

            # 查询音乐列表
            music_list, total = self.music_repository.get_music_list_by_author_id(
                author_id=author_id,
                user_id=user_id,
                page_num=page_num,
                page_size=page_size
            )

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=self._mask_vip(music_list, user_id), total=total)

        except Exception as e:
            logger.error(f"获取歌手音乐列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取歌手音乐列表失败: {str(e)}", data=None)

    async def get_favorite_authors(
            self,
            user_id: str
    ) -> ResultEntity:
        """
        获取当前用户喜欢的歌手列表

        根据用户ID查询歌手收藏表，再关联查询歌手详情

        Args:
            user_id: 当前用户ID

        Returns:
            ResultEntity: 歌手列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            # 查询用户喜欢的歌手列表
            author_list = self.music_repository.get_favorite_authors_by_user_id(
                user_id=user_id
            )

            # 使用 ResultUtil 返回数据
            return ResultUtil.success(data=author_list, total=len(author_list))

        except Exception as e:
            logger.error(f"获取用户喜欢的歌手列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取用户喜欢的歌手列表失败: {str(e)}", data=None)

    async def insert_favorite_author(
            self,
            user_id: str,
            author_id: int
    ) -> ResultEntity:
        """
        添加喜欢的歌手

        Args:
            user_id: 当前用户ID
            author_id: 歌手ID

        Returns:
            ResultEntity: 操作结果
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not author_id or author_id <= 0:
                return ResultUtil.fail(msg="歌手ID不能为空", data=None)

            # 检查歌手是否存在
            if not self.music_repository.check_author_exists(author_id):
                return ResultUtil.fail(msg=f"歌手不存在: author_id={author_id}", data=None)

            # 检查是否已喜欢
            if self.music_repository.check_favorite_exists(user_id, author_id):
                return ResultUtil.fail(msg="已喜欢该歌手，无需重复添加", data=None)

            # 添加喜欢的歌手
            success = self.music_repository.insert_favorite_author(user_id, author_id)

            if success:
                return ResultUtil.success(data=1, msg="添加喜欢歌手成功")
            else:
                return ResultUtil.fail(msg="添加喜欢歌手失败", data=None)

        except Exception as e:
            logger.error(f"添加喜欢的歌手失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"添加喜欢的歌手失败: {str(e)}", data=None)

    async def delete_favorite_author(
            self,
            user_id: str,
            author_id: int
    ) -> ResultEntity:
        """
        删除喜欢的歌手

        Args:
            user_id: 当前用户ID
            author_id: 歌手ID

        Returns:
            ResultEntity: 操作结果
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not author_id or author_id <= 0:
                return ResultUtil.fail(msg="歌手ID不能为空", data=None)

            # 检查是否已喜欢
            if not self.music_repository.check_favorite_exists(user_id, author_id):
                return ResultUtil.fail(msg="未喜欢该歌手，无需删除", data=None)

            # 删除喜欢的歌手
            success = self.music_repository.delete_favorite_author(user_id, author_id)

            if success:
                return ResultUtil.success(data=1, msg="取消喜欢歌手成功")
            else:
                return ResultUtil.fail(msg="取消喜欢歌手失败", data=None)

        except Exception as e:
            logger.error(f"删除喜欢的歌手失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"删除喜欢的歌手失败: {str(e)}", data=None)

    async def get_music_record(
        self,
        user_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        page_num: int = 1,
        page_size: int = 20
    ) -> ResultEntity:
        """
        获取用户音乐播放记录

        按音乐去重，返回每首音乐的最新播放记录和播放总次数

        Args:
            user_id: 当前用户ID
            start_date: 开始时间（可选）
            end_date: 结束时间（可选）
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 播放记录列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 20
            if page_size > 500:
                page_size = 500

            # 验证时间范围
            if start_date and end_date and start_date > end_date:
                return ResultUtil.fail(msg="开始时间不能晚于结束时间", data=None)

            # 查询播放记录
            music_list, total = self.music_repository.get_music_record_with_times(
                user_id=user_id,
                start_date=start_date,
                end_date=end_date,
                page_num=page_num,
                page_size=page_size
            )

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=self._mask_vip(music_list, user_id), total=total)

        except Exception as e:
            logger.error(f"获取音乐播放记录失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取音乐播放记录失败: {str(e)}", data=None)

    async def _update_play_stat_async(self, user_id: str, music_id: int, play_time: Optional[datetime] = None) -> None:
        """异步更新播放统计表（用户维度 + 歌曲维度）。

        - 播放记录已经提交，这里失败**不影响播放记录、也不回滚**（只记 warning，靠对账脚本兜底）；
        - 后台任务不能用请求作用域的 Session（请求可能已结束），用独立 SessionLocal；
        - 两张表在同一个事务里提交，尽量保持一致。
        """
        session = None
        try:
            session = SessionLocal()
            repository = MusicRepository(session)
            repository.increment_music_user_play_stat(user_id, music_id, play_time)
            repository.increment_music_play_stat(music_id, play_time)
            session.commit()
            logger.info(f"[MusicService] 播放统计已更新: user_id={user_id}, music_id={music_id}")
        except Exception as e:
            if session:
                session.rollback()
            logger.warning(f"[MusicService] 播放统计更新失败（播放记录不受影响）: "
                           f"user_id={user_id}, music_id={music_id}, err={str(e)}")
        finally:
            if session:
                session.close()

    async def insert_music_record(
        self,
        user_id: str,
        record_data: InsertMusicRecordSchema
    ) -> ResultEntity:
        """
        添加音乐播放记录

        Args:
            user_id: 当前用户ID
            record_data: 播放记录请求数据

        Returns:
            ResultEntity: 新增记录ID
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not record_data.musicId or record_data.musicId <= 0:
                return ResultUtil.fail(msg="音乐ID不能为空", data=None)

            # 检查音乐是否存在
            if not self.music_repository.check_music_exists(record_data.musicId):
                return ResultUtil.fail(msg=f"音乐不存在: musicId={record_data.musicId}", data=None)

            # 插入播放记录（同步、是唯一的事实来源）
            result = self.music_repository.insert_music_record(
                music_id=record_data.musicId,
                user_id=user_id,
                platform=record_data.platform,
                version=record_data.version,
                device=record_data.device
            )

            if not result:
                return ResultUtil.fail(msg="插入播放记录失败", data=None)

            # 播放统计表异步更新：不阻塞响应、失败只记 warning，不影响已插入的播放记录（不回滚）
            asyncio.create_task(self._update_play_stat_async(
                user_id=user_id,
                music_id=record_data.musicId,
                play_time=getattr(result, "create_time", None)
            ))

            return ResultUtil.success(
                data=result.id,
                msg="播放记录添加成功"
            )

        except Exception as e:
            logger.error(f"添加音乐播放记录失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"添加播放记录失败: {str(e)}", data=None)

    async def insert_music_like(
        self,
        user_id: str,
        music_id: int
    ) -> ResultEntity:
        """
        添加音乐红心收藏

        Args:
            user_id: 当前用户ID
            music_id: 音乐ID

        Returns:
            ResultEntity: 新增记录ID
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not music_id or music_id <= 0:
                return ResultUtil.fail(msg="音乐ID不能为空", data=None)

            # 检查音乐是否存在
            if not self.music_repository.check_music_exists(music_id):
                return ResultUtil.fail(msg=f"音乐不存在: musicId={music_id}", data=None)

            # 添加收藏
            result = self.music_repository.insert_music_like(
                music_id=music_id,
                user_id=user_id
            )

            if result is None:
                return ResultUtil.fail(msg="添加收藏失败", data=None)

            if result == 0:
                return ResultUtil.fail(msg="您已收藏过该音乐", data=None)

            return ResultUtil.success(
                data=result,
                msg="收藏成功"
            )

        except Exception as e:
            logger.error(f"添加音乐收藏失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"添加收藏失败: {str(e)}", data=None)

    async def delete_music_like(
        self,
        user_id: str,
        music_id: int
    ) -> ResultEntity:
        """
        取消音乐红心收藏

        Args:
            user_id: 当前用户ID
            music_id: 音乐ID

        Returns:
            ResultEntity: 操作结果
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not music_id or music_id <= 0:
                return ResultUtil.fail(msg="音乐ID不能为空", data=None)

            # 检查是否已收藏
            if not self.music_repository.check_music_like_exists(music_id, user_id):
                return ResultUtil.fail(msg="您尚未收藏该音乐", data=None)

            # 取消收藏
            success = self.music_repository.delete_music_like(
                music_id=music_id,
                user_id=user_id
            )

            if not success:
                return ResultUtil.fail(msg="取消收藏失败", data=None)

            return ResultUtil.success(
                data=1,
                msg="取消收藏成功"
            )

        except Exception as e:
            logger.error(f"取消音乐收藏失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"取消收藏失败: {str(e)}", data=None)

    async def get_music_like_list(
        self,
        user_id: str,
        page_num: int = 1,
        page_size: int = 20
    ) -> ResultEntity:
        """
        获取用户收藏的音乐列表

        Args:
            user_id: 当前用户ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 收藏音乐列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 20
            if page_size > 500:
                page_size = 500

            # 查询收藏音乐列表
            music_list, total = self.music_repository.get_music_like_list(
                user_id=user_id,
                page_num=page_num,
                page_size=page_size
            )

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=self._mask_vip(music_list, user_id), total=total)

        except Exception as e:
            logger.error(f"获取用户收藏音乐列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取收藏列表失败: {str(e)}", data=None)

    async def search_music(
        self,
        user_id: str,
        keyword: str,
        page_num: int = 1,
        page_size: int = 20,
        search_mode: str = "normal",
        model_id: Optional[str] = None
    ) -> ResultEntity:
        """
        根据关键词搜索音乐

        在 song_name、author_name、album_name 三个字段上执行模糊匹配
        返回结果包含当前用户的收藏状态

        Args:
            user_id: 当前用户ID
            keyword: 搜索关键词
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 搜索结果列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not keyword or not keyword.strip():
                return ResultUtil.fail(msg="搜索关键词不能为空", data=None)

            # 关键词长度限制（防止过长的搜索词）
            keyword = keyword.strip()
            if len(keyword) > 100:
                return ResultUtil.fail(msg="搜索关键词不能超过100个字符", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 20
            if page_size > 500:
                page_size = 500

            # 智能模式：调用大模型生成查询条件（任何异常都回落普通搜索）
            if search_mode == "smart":
                return await self._smart_search(
                    user_id=user_id,
                    keyword=keyword,
                    page_num=page_num,
                    page_size=page_size,
                    model_id=model_id
                )

            # 普通模式：完全保持原逻辑（模糊匹配）
            return self._normal_search(user_id, keyword, page_num, page_size)

        except Exception as e:
            logger.error(f"搜索音乐失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"搜索音乐失败: {str(e)}", data=None)


    def _normal_search(self, user_id: str, keyword: str, page_num: int, page_size: int,
                       msg: Optional[str] = None) -> ResultEntity:
        """普通搜索（song_name / author_name / album_name 模糊匹配），智能模式的降级目标。"""
        music_list, total = self.music_repository.search_music_by_keyword(
            keyword=keyword,
            user_id=user_id,
            page_num=page_num,
            page_size=page_size
        )
        return ResultUtil.success(data=self._strip_play_url(self._mask_vip(music_list, user_id)), total=total, msg=msg)

    async def _smart_search(
        self,
        user_id: str,
        keyword: str,
        page_num: int,
        page_size: int,
        model_id: Optional[str]
    ) -> ResultEntity:
        """智能搜索：按 keyword 查缓存 → 没有则调大模型生成并存表 → 分页执行。

        - 缓存命中：直接复用 music_search_sql 表里该关键词的 sql_condition，仅在外层加 LIMIT/OFFSET 分页
        - 未命中：调用大模型生成 WHERE 条件，校验通过后写入缓存表
        - 任何一步拿不到有效 SQL（未传 modelId、模型不可用、无查询条件、条件不合法、执行失败）
          都回落到普通搜索，并在 msg 里给出可读提示；异常细节只写日志
        """
        from common.services.llm_service import generate_music_sql, validate_sql_condition

        if not model_id or not model_id.strip():
            return self._normal_search(user_id, keyword, page_num, page_size,
                                       msg="智能搜索缺少 modelId，已使用普通搜索")

        cache_key = keyword.strip()

        try:
            # ---- 1. 复用：按关键词查缓存 ----
            cached = self.search_sql_repository.get_by_keyword(cache_key, user_id)
            if cached is not None:
                ok, reason = validate_sql_condition(cached.sql_condition)
                if ok:
                    if not (cached.full_sql or "").strip():
                        # 兼容存量的老缓存行：补一份完整 SQL，便于查看/审计
                        from common.services.music_sql_builder import build_music_base_sql
                        self.search_sql_repository.upsert(
                            keyword=cache_key, user_id=user_id, model_id=cached.model_id,
                            sql_condition=cached.sql_condition,
                            search_keyword=cached.search_keyword, search_type=cached.search_type,
                            explanation=cached.explanation,
                            full_sql=build_music_base_sql(cached.sql_condition),
                        )
                        cached = self.search_sql_repository.get_by_keyword(cache_key, user_id)
                    try:
                        music_list, total = self.music_repository.search_music_by_condition(
                            condition=cached.sql_condition, keyword=keyword, user_id=user_id,
                            page_num=page_num, page_size=page_size
                        )
                        logger.info(f"[SmartSearch] 命中关键词缓存: keyword={cache_key}, user_id={user_id}")
                        return ResultUtil.success(data=self._strip_play_url(self._mask_vip(music_list, user_id)), total=total,
                                                  msg="智能搜索：复用已保存的查询条件")
                    except Exception as e:
                        logger.warning(f"[SmartSearch] 缓存 SQL 执行失败，删除缓存后重新生成: {str(e)}")
                        self.search_sql_repository.delete_by_keyword(cache_key, user_id)
                else:
                    logger.warning(f"[SmartSearch] 缓存的查询条件不合法（{reason}），重新生成")
                    self.search_sql_repository.delete_by_keyword(cache_key, user_id)

            # ---- 2. 生成：按 modelId 取模型配置，调用大模型 ----
            model_config = self.model_config_repository.get_model_by_id(model_id.strip())
            if model_config is None:
                return self._normal_search(user_id, keyword, page_num, page_size,
                                           msg="智能搜索模型不存在或已禁用，已使用普通搜索")

            # music 模块只需要 action=search 的提示词，agent 的工具调用（action=tool）规则不参与搜索
            intent = await generate_music_sql(keyword, model_config, user_id, search_only=True)

            if intent.get("action") != "search":
                logger.info(f"[SmartSearch] 大模型判定非查询意图: {intent.get('action')}")
                return self._normal_search(user_id, keyword, page_num, page_size,
                                           msg="智能搜索未识别出查询意图，已使用普通搜索")

            condition = (intent.get("sql_condition") or "").strip()
            if not condition:
                return self._normal_search(user_id, keyword, page_num, page_size,
                                           msg="智能搜索未生成有效查询条件，已使用普通搜索")

            # ---- 3. 校验：只读白名单 ----
            ok, reason = validate_sql_condition(condition)
            if not ok:
                logger.warning(f"[SmartSearch] 生成的查询条件不合法: {reason} | condition={condition}")
                return self._normal_search(user_id, keyword, page_num, page_size,
                                           msg=f"智能搜索生成的查询条件不合法（{reason}），已使用普通搜索")

            # ---- 4. 存表（按 keyword + user_id 唯一）----
            # sql_condition 存 WHERE 条件（执行时仍由 music_sql_builder 拼装），
            # full_sql 同时存一份「拼装后的完整 SQL（不含 LIMIT）」，方便直接看库里的最终语句
            from common.services.music_sql_builder import build_music_base_sql
            full_sql = build_music_base_sql(condition)
            self.search_sql_repository.upsert(
                keyword=cache_key,
                user_id=user_id,
                model_id=model_id.strip(),
                sql_condition=condition,
                search_keyword=intent.get("search_keyword"),
                search_type=intent.get("search_type"),
                explanation=intent.get("explanation"),
                full_sql=full_sql,
            )

            # ---- 5. 分页执行（LIMIT/OFFSET 加在 SQL 外层）----
            try:
                music_list, total = self.music_repository.search_music_by_condition(
                    condition=condition, keyword=keyword, user_id=user_id,
                    page_num=page_num, page_size=page_size
                )
            except Exception as e:
                logger.error(f"[SmartSearch] 执行生成的 SQL 失败: {str(e)}", exc_info=True)
                self.search_sql_repository.delete_by_keyword(cache_key, user_id)
                return self._normal_search(user_id, keyword, page_num, page_size,
                                           msg="智能搜索执行失败，已使用普通搜索")

            logger.info(f"[SmartSearch] 生成并执行成功: keyword={cache_key}, total={total}")
            return ResultUtil.success(data=self._strip_play_url(self._mask_vip(music_list, user_id)), total=total, msg="智能搜索：已生成查询条件")

        except Exception as e:
            logger.error(f"[SmartSearch] 智能搜索异常，降级普通搜索: {str(e)}", exc_info=True)
            return self._normal_search(user_id, keyword, page_num, page_size,
                                       msg="智能搜索异常，已使用普通搜索")

    async def query_music(
        self,
        user_id: str,
        query_params: MusicQuerySchema
    ) -> ResultEntity:
        """
        多条件查询音乐列表

        支持按歌曲名、歌手名、专辑名、语言、发布日期起始、标签进行组合查询
        所有条件均为可选

        Args:
            user_id: 当前用户ID
            query_params: 查询参数

        Returns:
            ResultEntity: 符合条件的音乐列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            # 构建查询参数
            song_name = query_params.songName
            author_name = query_params.authorName
            album_name = query_params.albumName
            language = query_params.language
            publish_start = query_params.publishStart
            label = query_params.label
            page_num = query_params.pageNum
            page_size = query_params.pageSize

            # 分页参数校验
            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 20
            if page_size > 500:
                page_size = 500

            # 执行查询
            music_list, total = self.music_repository.query_music_by_conditions(
                user_id=user_id,
                song_name=song_name,
                author_name=author_name,
                album_name=album_name,
                language=language,
                publish_start=publish_start,
                label=label,
                page_num=page_num,
                page_size=page_size
            )

            # 使用 ResultUtil 返回数据（自动转换驼峰）
            return ResultUtil.success(data=self._mask_vip(music_list, user_id), total=total)

        except Exception as e:
            logger.error(f"多条件查询音乐失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"查询音乐失败: {str(e)}", data=None)

    async def get_author_category_list(self) -> ResultEntity:
        """
        获取所有可用的歌手分类列表

        查询 disabled = 0 的分类，按 rank 降序排列

        Returns:
            ResultEntity: 歌手分类列表
        """
        try:
            category_list = self.music_repository.get_author_category_list()

            return ResultUtil.success(
                data=category_list,
                total=len(category_list)
            )

        except Exception as e:
            logger.error(f"获取歌手分类列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取歌手分类失败: {str(e)}", data=None)

    async def get_favorite_directory_list(
        self,
        user_id: str,
        music_id: Optional[int] = None
    ) -> ResultEntity:
        """
        获取用户的所有音乐收藏夹列表

        Args:
            user_id: 当前用户ID
            music_id: 要检查的音乐ID（**可不传**；不传时 checked 全部为 0）

        Returns:
            ResultEntity: 收藏夹列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            # music_id 可以为空：不传时 SQL 里 t3.music_id = NULL 不匹配，checked 全部为 0
            # 获取收藏夹列表
            directory_list = self.music_repository.get_favorite_directory_list(
                user_id=user_id,
                music_id=music_id
            )

            return ResultUtil.success(
                data=directory_list,
                total=len(directory_list)
            )

        except Exception as e:
            logger.error(f"获取收藏夹列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取收藏夹列表失败: {str(e)}", data=None)

    async def create_favorite_directory(
        self,
        user_id: str,
        name: str
    ) -> ResultEntity:
        """
        创建音乐收藏夹

        Args:
            user_id: 当前用户ID
            name: 收藏夹名称

        Returns:
            ResultEntity: 创建的收藏夹
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not name or not name.strip():
                return ResultUtil.fail(msg="收藏夹名称不能为空", data=None)

            name = name.strip()
            if len(name) > 100:
                return ResultUtil.fail(msg="收藏夹名称不能超过100个字符", data=None)

            # 创建收藏夹
            result = self.music_repository.create_favorite_directory(
                user_id=user_id,
                name=name
            )

            if not result:
                return ResultUtil.fail(msg="收藏夹名称已存在", data=None)

            return ResultUtil.success(
                data=result,
                msg="收藏夹创建成功"
            )

        except Exception as e:
            logger.error(f"创建收藏夹失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"创建收藏夹失败: {str(e)}", data=None)

    async def delete_favorite_directory(
        self,
        user_id: str,
        directory_id: int
    ) -> ResultEntity:
        """
        删除音乐收藏夹

        Args:
            user_id: 当前用户ID
            directory_id: 收藏夹ID

        Returns:
            ResultEntity: 操作结果
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not directory_id or directory_id <= 0:
                return ResultUtil.fail(msg="收藏夹ID不能为空", data=None)

            # 删除收藏夹
            success = self.music_repository.delete_favorite_directory(
                user_id=user_id,
                directory_id=directory_id
            )

            if not success:
                return ResultUtil.fail(msg="收藏夹不存在或无权限删除", data=None)

            return ResultUtil.success(
                data=1,
                msg="收藏夹删除成功"
            )

        except Exception as e:
            logger.error(f"删除收藏夹失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"删除收藏夹失败: {str(e)}", data=None)

    async def get_music_list_by_favorite_id(
        self,
        user_id: str,
        favorite_id: int,
        page_num: int = 1,
        page_size: int = 20
    ) -> ResultEntity:
        """
        根据收藏夹ID获取音乐列表

        Args:
            user_id: 当前用户ID
            favorite_id: 收藏夹ID
            page_num: 页码，从1开始
            page_size: 每页数量

        Returns:
            ResultEntity: 音乐列表
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not favorite_id or favorite_id <= 0:
                return ResultUtil.fail(msg="收藏夹ID不能为空", data=None)

            if page_num < 1:
                page_num = 1

            if page_size < 1:
                page_size = 20
            if page_size > 500:
                page_size = 500

            # 查询音乐列表
            music_list, total = self.music_repository.get_music_list_by_favorite_id(
                user_id=user_id,
                favorite_id=favorite_id,
                page_num=page_num,
                page_size=page_size
            )

            return ResultUtil.success(data=self._mask_vip(music_list, user_id), total=total)

        except Exception as e:
            logger.error(f"获取收藏夹音乐列表失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"获取音乐列表失败: {str(e)}", data=None)

    async def update_favorite_directory(
        self,
        user_id: str,
        update_data: FavoriteDirectoryUpdateSchema
    ) -> ResultEntity:
        """
        更新收藏夹名称

        Args:
            user_id: 当前用户ID
            update_data: 更新请求数据

        Returns:
            ResultEntity: 操作结果
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not update_data.id or update_data.id <= 0:
                return ResultUtil.fail(msg="收藏夹ID不能为空", data=None)

            if not update_data.name or not update_data.name.strip():
                return ResultUtil.fail(msg="收藏夹名称不能为空", data=None)

            name = update_data.name.strip()
            if len(name) > 100:
                return ResultUtil.fail(msg="收藏夹名称不能超过100个字符", data=None)

            # 更新收藏夹名称
            success = self.music_repository.update_favorite_directory(
                user_id=user_id,
                favorite_id=update_data.id,
                new_name=name
            )

            if not success:
                return ResultUtil.fail(msg="收藏夹不存在或无权限修改", data=None)

            return ResultUtil.success(data=1, msg="收藏夹名称更新成功")

        except Exception as e:
            logger.error(f"更新收藏夹名称失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"更新收藏夹名称失败: {str(e)}", data=None)

    async def is_music_favorite(
        self,
        user_id: str,
        music_id: int
    ) -> ResultEntity:
        """
        查询音乐是否已被当前用户收藏

        Args:
            user_id: 当前用户ID
            music_id: 音乐ID

        Returns:
            ResultEntity: 收藏数量
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not music_id or music_id <= 0:
                return ResultUtil.fail(msg="音乐ID不能为空", data=None)

            # 查询收藏数量
            count = self.music_repository.is_music_favorite(
                user_id=user_id,
                music_id=music_id
            )

            return ResultUtil.success(
                data=count,
                msg=None
            )

        except Exception as e:
            logger.error(f"查询音乐收藏状态失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"查询收藏状态失败: {str(e)}", data=None)

    async def insert_music_favorite(
        self,
        user_id: str,
        music_id: int,
        favorite_ids: List[int]
    ) -> ResultEntity:
        """
        将音乐添加到收藏夹

        先删除该音乐在所有收藏夹中的记录，再批量插入新的收藏记录

        Args:
            user_id: 当前用户ID
            music_id: 音乐ID
            favorite_ids: 收藏夹ID列表

        Returns:
            ResultEntity: 新增的收藏记录数
        """
        try:
            # 参数校验
            if not user_id:
                return ResultUtil.fail(msg="用户ID不能为空", data=None)

            if not music_id or music_id <= 0:
                return ResultUtil.fail(msg="音乐ID不能为空", data=None)

            # 如果收藏夹列表为空，相当于清空该音乐的所有收藏
            if favorite_ids is None:
                favorite_ids = []

            # 检查音乐是否存在
            if not self.music_repository.check_music_exists(music_id):
                return ResultUtil.fail(msg=f"音乐不存在: musicId={music_id}", data=None)

            # 添加音乐到收藏夹
            insert_count = self.music_repository.insert_music_favorite(
                user_id=user_id,
                music_id=music_id,
                favorite_ids=favorite_ids
            )

            if insert_count == 0 and favorite_ids:
                return ResultUtil.fail(msg="所有收藏夹均无效或无权限", data=None)

            return ResultUtil.success(
                data=insert_count,
                msg=f"已收藏到 {insert_count} 个收藏夹"
            )

        except Exception as e:
            logger.error(f"添加音乐到收藏夹失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(msg=f"添加收藏失败: {str(e)}", data=None)


from typing import Optional

from fastapi import APIRouter, Depends, Query, Header, HTTPException

from common.utils.result_util import ResultEntity
from pay.services.pay_service import PayService

router = APIRouter(
    prefix="/service/pay",
    tags=["pay"],
    responses={404: {"description": "Not found"}}
)


def get_user_id_from_header(x_user_id: str = Header(None, alias="X-User-Id")):
    """从网关传递的header中获取用户ID"""
    if not x_user_id:
        raise HTTPException(status_code=401, detail="未提供用户标识")
    return x_user_id


@router.get("/getUserVipInfo", response_model=ResultEntity)
async def get_user_vip_info(
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    查询当前用户最近一次会员情况（套餐 / 到期时间 / 是否会员 / 是否过期）

    前端展示「是否会员、是否已过期、会员过期时间、过期多少天」都用这个接口：

    - isVip：是否为有效会员（isForever=1 或 expireTime > 当前时间）
    - isExpired：会员是否已过期（有过会员记录但 expireTime 已过）
    - expireTime：会员到期时间（yyyy-MM-dd HH:mm:ss；永久会员为 9999-12-31 23:59:59）
    - packageId / packageName：最近一次购买的套餐
    - 过期多少天由前端按 expireTime 与当前时间计算（服务端不返回天数）

    没有会员记录时：isVip=false, isExpired=false，其余字段为 null。

    Returns:
        ResultEntity: {isVip, isExpired, isForever, vipLevel, startTime, expireTime,
                       packageId, packageName, lastOrderNo}
    """
    return await pay_service.get_user_vip_info(user_id=current_user_id)


@router.get("/getVipPackageList", response_model=ResultEntity)
async def get_vip_package_list(
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    查询会员套餐列表（月度套餐 / 季度套餐 / 年度套餐…）

    只返回上架（status=1）的套餐，按 sort 升序、id 升序。
    不依赖用户身份（无需 X-User-Id）。

    返回字段：id、name、packageType（duration/forever）、price、originalPrice（划线价）、
    durationDays、description、benefit（权益说明，数组）、isRecommend、sort、status

    Returns:
        ResultEntity: 套餐列表（total=条数）
    """
    return await pay_service.get_vip_package_list()


@router.get("/getPendingVipOrder", response_model=ResultEntity)
async def get_pending_vip_order(
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    查询当前用户的待支付会员订单（vip_order.pay_status=0，取最新一笔）

    返回字段：hasPendingOrder / orderNo / payStatus / payType / payTime / price / packageId /
    packageName / durationDays / vipStartTime / vipExpireTime / createTime
    （没有待支付订单时 hasPendingOrder=false，其余订单字段为 null）
    """
    return await pay_service.get_pending_vip_order(user_id=current_user_id)


@router.post("/cancelVipOrder", response_model=ResultEntity)
async def cancel_vip_order(
    orderNo: str = Query(..., description="订单号"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    取消待支付的会员订单（payStatus 0 -> 2）

    - 只能取消自己的待支付订单：不存在 / 别人的订单 -> FAIL「订单不存在」
    - 已支付 -> FAIL「订单已支付，无法取消」；已取消 -> 幂等 SUCCESS「订单已取消」
    - 已取消的订单不能再支付（payVipOrder 会提示「订单状态不可支付」）
    """
    return await pay_service.cancel_vip_order(user_id=current_user_id, order_no=orderNo)


@router.post("/createVipOrder", response_model=ResultEntity)
async def create_vip_order(
    packageId: int = Query(..., description="套餐ID（getVipPackageList 返回的 id）"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    创建会员订单（待支付）

    只允许购买上架（status=1）的套餐；订单里存套餐名/价格/天数的快照。
    本接口不改会员状态，拿到 orderNo 后调用 payVipOrder 完成支付。

    Returns:
        ResultEntity: {orderNo, payStatus=0, price, packageId, packageName, durationDays, ...}
    """
    return await pay_service.create_vip_order(
        user_id=current_user_id,
        package_id=packageId
    )


@router.post("/payVipOrder", response_model=ResultEntity)
async def pay_vip_order(
    orderNo: str = Query(..., description="订单号（createVipOrder 返回的 orderNo）"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    支付会员订单（mock 支付，直接成功）并开通/续费会员

    到期时间（续费叠加）：
      base = max(now(), 当前 expireTime)；newExpire = base + 套餐 durationDays
      - 还没过期：在原到期时间上继续加（剩 10 天 + 月度 30 天 = 剩 40 天）
      - 已过期 / 首次购买：从现在开始算
      - 永久会员 / 永久套餐：保持永久，不叠加

    订单已支付时接口幂等（返回当前状态，不会重复叠加）；本项目不支持退款。

    Returns:
        ResultEntity: {orderNo, payStatus=1, payType=mock, payTime, price, durationDays,
                       isVip, isExpired, isForever, vipLevel, startTime, expireTime, lastOrderNo, ...}
    """
    return await pay_service.pay_vip_order(
        user_id=current_user_id,
        order_no=orderNo
    )


# ==================== 单曲购买（music_order 订单 + user_music_purchase 权益，永久有效） ====================


@router.get("/getMusicSaleInfo", response_model=ResultEntity)
async def get_music_sale_info(
    musicId: int = Query(..., description="歌曲ID"),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    查询单曲售卖信息（购买弹窗 / agent 确认话术用，不依赖用户身份）

    返回：{musicId, songName, authorName, cover, needVip, price, canBuy}
    canBuy = needVip=1 且 price>0（只有会员专享且设了价的歌才允许单曲购买）。

    Returns:
        ResultEntity: 单曲售卖信息
    """
    return await pay_service.get_music_sale_info(music_id=musicId)


@router.post("/createMusicOrder", response_model=ResultEntity)
async def create_music_order(
    musicId: int = Query(..., description="歌曲ID（music.id）"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    创建单曲订单（待支付）

    规则（校验顺序）：
      1. 歌曲必须存在；只有 needVip=1 且 price>0 的歌可以买（免费歌提示「该歌曲为免费歌曲，无需购买」）；
      2. 有效会员不能下单：「您已是会员，可直接播放完整版，无需购买」；
      3. 已购（user_music_purchase 有记录）：「您已购买过该单曲，无需重复购买」；
      4. 同一首歌已有待支付订单：「您有未支付订单（订单号）…」；
    价格/歌名/歌手/封面都来自 DB（music 表），下单时做快照；本接口只下单，支付走 payMusicOrder。

    Returns:
        ResultEntity: {orderNo, payStatus=0, price, musicId, songName, authorName, cover, createTime, isPurchased=false}
    """
    return await pay_service.create_music_order(user_id=current_user_id, music_id=musicId)


@router.post("/payMusicOrder", response_model=ResultEntity)
async def pay_music_order(
    orderNo: str = Query(..., description="订单号（createMusicOrder 返回的 orderNo）"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    支付单曲订单（mock 支付，直接成功）并写入已购权益（永久有效）

    - 订单已支付时幂等（返回当前状态，不会重复写权益）
    - 事务：FOR UPDATE 锁订单行 → 待支付→已支付 → INSERT IGNORE 写 user_music_purchase → commit
    - 不支持退款；购买后永久有效（不受会员到期影响）

    Returns:
        ResultEntity: {orderNo, payStatus=1, payType=mock, payTime, price, musicId, songName, isPurchased=true, ...}
    """
    return await pay_service.pay_music_order(user_id=current_user_id, order_no=orderNo)


@router.post("/cancelMusicOrder", response_model=ResultEntity)
async def cancel_music_order(
    orderNo: str = Query(..., description="订单号"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    取消待支付的单曲订单

    - 只有待支付（payStatus=0）能取消，取消后 payStatus=2
    - 已支付不能取消：「订单已支付，无法取消」；已取消幂等返回
    """
    return await pay_service.cancel_music_order(user_id=current_user_id, order_no=orderNo)


@router.get("/getMusicOrderList", response_model=ResultEntity)
async def get_music_order_list(
    pageNum: int = Query(1, description="页码，从1开始"),
    pageSize: int = Query(20, description="每页数量（上限 500）"),
    payStatus: Optional[int] = Query(None, description="支付状态过滤：0=待支付 1=已支付 2=已取消；不传查全部"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    我的单曲订单列表（按下单时间倒序分页），可传 payStatus 过滤

    Returns:
        ResultEntity: 订单列表（含 isPurchased），total 为订单总数
    """
    return await pay_service.get_music_order_list(
        user_id=current_user_id, page_num=pageNum, page_size=pageSize, pay_status=payStatus
    )


@router.get("/getMusicPurchaseList", response_model=ResultEntity)
async def get_music_purchase_list(
    pageNum: int = Query(1, description="页码，从1开始"),
    pageSize: int = Query(20, description="每页数量（上限 500）"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    我已购的单曲列表（按购买时间倒序分页，永久有效）

    返回字段：musicId、songName、authorName、cover、price、orderNo、payTime
    （歌曲信息取 music 表最新值，歌曲已删除时用订单快照兜底）

    Returns:
        ResultEntity: 已购单曲列表，total 为已购条数
    """
    return await pay_service.get_music_purchase_list(
        user_id=current_user_id, page_num=pageNum, page_size=pageSize
    )


@router.get("/isMusicPurchased", response_model=ResultEntity)
async def is_music_purchased(
    musicId: int = Query(..., description="歌曲ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    单曲是否已购买（详情页 / 播放页判断用）

    Returns:
        ResultEntity: {musicId, isPurchased, orderNo, payTime}
    """
    return await pay_service.is_music_purchased(user_id=current_user_id, music_id=musicId)

@router.get("/getPendingMusicOrder", response_model=ResultEntity)
async def get_pending_music_order(
    musicId: int = Query(..., description="歌曲ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    pay_service: PayService = Depends()
) -> ResultEntity:
    """
    查询当前用户某首歌曲的待支付单曲订单（下单前判断 / 引导继续支付用）

    - 同一用户同一首歌只允许有一笔待支付订单（payStatus=0）；有待支付订单时 createMusicOrder 会被拦截
      （status=FAIL, msg="您有未支付订单（订单号），请先支付或取消后再下单"，且 data 里带这笔待支付订单）
    - 返回：hasPendingOrder / orderNo / payStatus / payType / payTime / price / musicId / songName /
      authorName / cover / createTime / isPurchased（没有待支付订单时 hasPendingOrder=false，其余为 null）
    """
    return await pay_service.get_pending_music_order(user_id=current_user_id, music_id=musicId)

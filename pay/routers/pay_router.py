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

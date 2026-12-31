"""ReAct 会员 / 单曲购买工具（langchain 原生 @tool，一次请求构造一次，userId 由服务端绑定）。

工具清单（6 个，与 Spring 侧 AgentPayTool 的 @Tool 方法一一对应）：
    1. queryVipPackages()                    查询上架会员套餐（名称 / 现价 / 原价 / 天数 / 权益）
    2. getUserVipInfo()                      查询当前用户会员状态（是否会员 / 到期时间 / 最近套餐）
    3. createVipOrder(packageId?, packageName?, confirmed)  购买套餐下单：confirmed=false 只确认，true 才下单
    4. payVipOrder(orderNo?, confirmed)      支付会员订单（mock）：confirmed=false 只确认，true 才支付
    5. createMusicOrder(musicId?, songName?, confirmed)     单曲下单：confirmed=false 只确认，true 才下单
    6. payMusicOrder(orderNo?, confirmed)    支付单曲订单（mock，购买后永久有效）：confirmed=false 只确认，true 才支付

安全约束（两步确认）：confirmed=false 只把「待确认意图」写入上下文（5 分钟有效），不下单/不支付；
confirmed=true 时必须校验上下文里有未过期、套餐/订单一致的待确认记录，否则直接拒绝 ——
模型即便误传 confirmed=true 也不会凭空下单。

规则不重复实现：全部复用 pay 模块 PayService（get_vip_package_list / get_user_vip_info / create_vip_order / pay_vip_order）。
"""
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from agent.graph.react_context import ReActContext

logger = logging.getLogger("agent")

# 会员购买/支付的「待确认」有效期（秒）：超过后 confirmed=true 一律拒绝，必须重新向用户确认
VIP_CONFIRM_TTL_SECONDS = 300


def _fmt_money(value: Any) -> str:
    """价格格式化：40 -> 40.00"""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def _parse_time(text: Any) -> Optional[datetime]:
    """解析 yyyy-MM-dd HH:mm:ss（接口返回的到期时间格式）"""
    if not text:
        return None
    try:
        return datetime.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _vip_expire_after(vip_info: Dict[str, Any], duration_days: int) -> str:
    """按 pay 模块的续费叠加规则算「购买后的到期时间」：base = max(now, 当前到期时间) + 天数"""
    if not duration_days:
        return "永久有效"
    base = datetime.now()
    expire = _parse_time(vip_info.get("expireTime"))
    if expire and expire > base:
        base = expire
    return (base + timedelta(days=int(duration_days))).strftime("%Y-%m-%d %H:%M:%S")


def build_pay_tools(ctx: ReActContext, repository, db, user_id: str) -> List[Any]:
    """构造本次请求的会员工具（闭包绑定 ctx / 仓储 / 用户，模型不需要传 userId）。"""

    # ---------- 会员套餐 / 购买（复用 pay 模块 PayService，规则不重复实现） ----------

    class CreateVipOrderArgs(BaseModel):
        packageId: Optional[int] = Field(None, description="套餐 id（先调用 queryVipPackages 拿到 id）；与 packageName 二选一")
        packageName: Optional[str] = Field(None, description="套餐名称，如「季度套餐」或「季度」（模糊匹配）；与 packageId 二选一")
        confirmed: bool = Field(False, description="用户是否已明确确认购买：第一次调用必须为 false（只返回确认话术，不下单）；用户回复确认后再传 true")

    class PayVipOrderArgs(BaseModel):
        orderNo: Optional[str] = Field(None, description="订单号（省略时用刚创建的那笔订单）")
        confirmed: bool = Field(False, description="用户是否已明确确认支付：第一次调用必须为 false（只返回支付确认话术）；用户确认后再传 true")

    def _match_package(packages: List[Dict[str, Any]], package_id: Optional[int], package_name: Optional[str]):
        """按 id 或名称在上架套餐里定位唯一套餐，返回 (pkg, 错误提示)"""
        if package_id:
            for pkg in packages:
                if int(pkg.get("id") or 0) == int(package_id):
                    return pkg, ""
            return None, f"没有找到 id={package_id} 的上架套餐，请先调用 queryVipPackages 查看可选套餐。"
        name = (package_name or "").strip()
        if not name:
            return None, "请提供套餐名称或套餐 id（可先调用 queryVipPackages 查看）。"
        exact = [p for p in packages if str(p.get("name") or "").strip() == name]
        if len(exact) == 1:
            return exact[0], ""
        fuzzy = [p for p in packages if name in str(p.get("name") or "")]
        if len(fuzzy) == 1:
            return fuzzy[0], ""
        if len(fuzzy) > 1:
            opts = "、".join(f"{p.get('name')}（id={p.get('id')}）" for p in fuzzy)
            return None, f"「{name}」匹配到多个套餐：{opts}。请先向用户确认是哪一个，再用 packageId 调用。"
        opts = "、".join(f"{p.get('name')}（id={p.get('id')}）" for p in packages)
        return None, f"没有找到名称包含「{name}」的套餐。可选套餐：{opts}。"

    @tool("queryVipPackages")
    async def query_vip_packages() -> str:
        """查询当前可购买的会员套餐（名称、现价、原价、有效天数、权益）"""
        try:
            from pay.services.pay_service import PayService
            res = await PayService(db).get_vip_package_list()
            packages = res.data or []
            ctx.tool_calls += 1
            if not packages:
                return "暂时没有可购买的会员套餐。"
            lines = [f"当前可购买的会员套餐（共 {len(packages)} 个）："]
            for idx, pkg in enumerate(packages, 1):
                price = _fmt_money(pkg.get("price"))
                original = pkg.get("originalPrice")
                original_text = f"（原价 {_fmt_money(original)} 元）" if original not in (None, "", 0) else ""
                days = pkg.get("durationDays") or 0
                days_text = f"{days} 天" if int(days or 0) > 0 else "永久有效"
                desc = f"，{pkg.get('description')}" if pkg.get("description") else ""
                recommend = "【推荐】" if int(pkg.get("isRecommend") or 0) == 1 else ""
                lines.append(f"{idx}. {pkg.get('name')}（id={pkg.get('id')}）{price} 元{original_text}，{days_text}{desc}{recommend}")
            logger.info(f"[agent-react] queryVipPackages -> {len(packages)} 个套餐")
            return "\n".join(lines)
        except Exception as e:
            logger.error(f"[agent-react] queryVipPackages 失败: {e}", exc_info=True)
            return f"查询会员套餐失败：{e}"

    @tool("getUserVipInfo")
    async def get_user_vip_info() -> str:
        """查询当前用户的会员状态（是否有效会员、到期时间、最近购买的套餐）"""
        try:
            from pay.services.pay_service import PayService
            res = await PayService(db).get_user_vip_info(user_id)
            info = res.data or {}
            ctx.tool_calls += 1
            if int(info.get("isForever") or 0) == 1:
                return "你当前是永久会员，无需再购买套餐。"
            if info.get("isVip"):
                return (f"你当前是有效会员，套餐「{info.get('packageName') or '-'}」，"
                        f"到期时间 {info.get('expireTime') or '-'}。")
            if info.get("isExpired"):
                return (f"你还不是有效会员：此前购买过「{info.get('packageName') or '-'}」，"
                        f"已于 {info.get('expireTime') or '-'} 过期。")
            return "你还不是会员，暂无购买记录。"
        except Exception as e:
            logger.error(f"[agent-react] getUserVipInfo 失败: {e}", exc_info=True)
            return f"查询会员状态失败：{e}"

    @tool("createVipOrder", args_schema=CreateVipOrderArgs)
    async def create_vip_order(packageId: Optional[int] = None, packageName: Optional[str] = None,
                               confirmed: bool = False) -> str:
        """购买会员套餐（下单）。必须先 confirmed=false 向用户确认，用户明确确认后再 confirmed=true 才真正下单。"""
        try:
            from pay.services.pay_service import PayService
            pay = PayService(db)
            packages = (await pay.get_vip_package_list()).data or []
            pkg, err = _match_package(packages, packageId, packageName)
            if err:
                return err
            pkg_id = int(pkg.get("id"))
            pkg_name = str(pkg.get("name"))
            price = _fmt_money(pkg.get("price"))
            days = int(pkg.get("durationDays") or 0)

            vip_info = (await pay.get_user_vip_info(user_id)).data or {}
            if int(vip_info.get("isForever") or 0) == 1:
                ctx.pending_vip_order = None
                return "你已经是永久会员了，无需购买套餐。"

            now = time.time()
            if not confirmed:
                # 第一步：只写「待确认」上下文，不下单
                ctx.pending_vip_order = {
                    "packageId": pkg_id, "packageName": pkg_name, "price": pkg.get("price"),
                    "durationDays": days, "ts": now,
                }
                ctx.pending_vip_pay = None
                ctx.tool_calls += 1
                original = pkg.get("originalPrice")
                original_text = f"（原价 {_fmt_money(original)} 元）" if original not in (None, "", 0) else ""
                days_text = f"{days} 天" if days > 0 else "永久有效"
                lines = [f"确认购买「{pkg_name}」吗？",
                         f"- 价格：{price} 元{original_text}",
                         f"- 有效期：{days_text}"]
                if vip_info.get("isVip"):
                    lines.append(f"- 你当前会员到期时间：{vip_info.get('expireTime') or '-'}，"
                                 f"购买后到期时间：{_vip_expire_after(vip_info, days)}（续费叠加）")
                elif vip_info.get("isExpired"):
                    lines.append(f"- 你之前的会员已于 {vip_info.get('expireTime') or '-'} 过期，"
                                 f"购买后到期时间：{_vip_expire_after(vip_info, days)}")
                lines.append("回复「确认」我就为你下单；回复「取消」则不购买。")
                logger.info(f"[agent-react] createVipOrder(确认前) package={pkg_name}(id={pkg_id}) price={price}")
                return "\n".join(lines)

            # 第二步：真正下单 —— 必须校验「之前确实向用户确认过且套餐一致且未过期」
            pending = ctx.pending_vip_order
            if not pending:
                return ("还没有向用户确认过购买：请先调用 createVipOrder(confirmed=false) 把套餐/价格/到期时间告诉用户，"
                        "等用户明确确认后再调用 createVipOrder(confirmed=true)。")
            if now - float(pending.get("ts") or 0) > VIP_CONFIRM_TTL_SECONDS:
                ctx.pending_vip_order = None
                return "这次确认已经超过 5 分钟失效了，请重新向用户确认购买。"
            if int(pending.get("packageId") or 0) != pkg_id:
                return "用户确认的套餐与本次请求不一致，请重新向用户确认要购买哪个套餐。"

            pending_order = await repository.get_pending_vip_order(user_id)
            if pending_order:
                ctx.pending_vip_order = None
                return (f"你已有一笔待支付订单 {pending_order.get('orderNo')}"
                        f"（{pending_order.get('packageName')}，{_fmt_money(pending_order.get('price'))} 元），"
                        f"请先完成支付后再重新下单。")

            res = await pay.create_vip_order(user_id, pkg_id)
            if res.status != "SUCCESS":
                return f"下单失败：{res.msg or '未知原因'}"
            data = res.data or {}
            ctx.pending_vip_order = None
            ctx.last_vip_order = {
                "orderNo": data.get("orderNo"), "packageName": data.get("packageName"),
                "price": data.get("price"), "ts": now,
            }
            ctx.tool_calls += 1
            logger.info(f"[agent-react] createVipOrder(已确认) -> orderNo={data.get('orderNo')} price={data.get('price')}")
            return (f"已为你下单：订单号 {data.get('orderNo')}，套餐「{data.get('packageName') or pkg_name}」，"
                    f"金额 {_fmt_money(data.get('price') or price)} 元，状态：待支付。")
        except Exception as e:
            logger.error(f"[agent-react] createVipOrder 失败: {e}", exc_info=True)
            return f"下单失败：{e}"

    @tool("payVipOrder", args_schema=PayVipOrderArgs)
    async def pay_vip_order(orderNo: Optional[str] = None, confirmed: bool = False) -> str:
        """支付会员订单（mock 支付，立即开通/续费会员）。必须先 confirmed=false 向用户确认，用户明确确认后再 confirmed=true 才真正支付。"""
        try:
            from pay.services.pay_service import PayService
            pay = PayService(db)
            last_order = ctx.last_vip_order or {}
            order_no = (orderNo or "").strip() or str(last_order.get("orderNo") or "")
            if not order_no:
                return "目前没有可支付的订单：请先下单（createVipOrder），拿到订单号后再支付。"
            order_meta = last_order if str(last_order.get("orderNo") or "") == order_no else {"orderNo": order_no}
            now = time.time()

            if not confirmed:
                ctx.pending_vip_pay = {"orderNo": order_no, "ts": now}
                ctx.tool_calls += 1
                lines = [f"确认支付订单 {order_no} 吗？"]
                if order_meta.get("packageName"):
                    lines.append(f"- 套餐：{order_meta.get('packageName')}")
                if order_meta.get("price") is not None:
                    lines.append(f"- 金额：{_fmt_money(order_meta.get('price'))} 元")
                lines.append("确认后我会调用 mock 支付并立即为你开通/续费会员。")
                return "\n".join(lines)

            pending_pay = ctx.pending_vip_pay
            if not pending_pay:
                return ("还没有向用户确认过支付：请先调用 payVipOrder(confirmed=false) 把订单号/金额告诉用户，"
                        "等用户明确确认后再调用 payVipOrder(confirmed=true)。")
            if now - float(pending_pay.get("ts") or 0) > VIP_CONFIRM_TTL_SECONDS:
                ctx.pending_vip_pay = None
                return "这次支付确认已经超过 5 分钟失效了，请重新向用户确认支付。"
            if str(pending_pay.get("orderNo")) != order_no:
                return "用户确认支付的订单与本次请求不一致，请重新向用户确认订单号。"

            res = await pay.pay_vip_order(user_id, order_no)
            if res.status != "SUCCESS":
                return f"支付失败：{res.msg or '未知原因'}"
            data = res.data or {}
            ctx.pending_vip_pay = None
            ctx.last_vip_order = None
            ctx.tool_calls += 1
            logger.info(f"[agent-react] payVipOrder(已确认) -> orderNo={order_no} expire={data.get('expireTime')}")
            expire = data.get("expireTime") or data.get("vipExpireTime") or "-"
            return f"支付成功！会员已开通/续费，当前到期时间：{expire}。"
        except Exception as e:
            logger.error(f"[agent-react] payVipOrder 失败: {e}", exc_info=True)
            return f"支付失败：{e}"


    # ==================== 单曲购买（两步确认；规则/校验全部在 pay 模块 PayService 里） ====================

    class CreateMusicOrderArgs(BaseModel):
        musicId: Optional[int] = Field(None, description="歌曲 id（先调用 queryMusic 或让用户确认歌曲）；与 songName 二选一")
        songName: Optional[str] = Field(None, description="歌曲名（模糊匹配；上一步只查到 1 首歌时可省略）")
        confirmed: bool = Field(False, description="用户是否已明确确认购买：第一次调用必须为 false（只返回确认话术，不下单）；用户回复确认后再传 true")

    class PayMusicOrderArgs(BaseModel):
        orderNo: Optional[str] = Field(None, description="订单号（省略时用刚创建的那笔单曲订单）")
        confirmed: bool = Field(False, description="用户是否已明确确认支付：第一次调用必须为 false（只返回支付确认话术）；用户确认后再传 true")

    @tool("createMusicOrder", args_schema=CreateMusicOrderArgs)
    async def create_music_order(musicId: Optional[int] = None, songName: Optional[str] = None,
                                 confirmed: bool = False) -> str:
        """购买单曲（下单，购买后永久有效）。必须先 confirmed=false 向用户确认歌曲/价格，用户明确确认后再 confirmed=true 才真正下单。"""
        try:
            from pay.services.pay_service import PayService
            pay = PayService(db)
            now = time.time()

            # ---------- 定位歌曲：musicId 优先，其次 songName，其次上一步唯一查询结果 ----------
            target_id: Optional[int] = None
            if musicId:
                target_id = int(musicId)
            elif (songName or "").strip():
                rows = await repository.search_music_by_keyword((songName or "").strip(), limit=5, user_id=user_id) or []
                if not rows:
                    return f"没有找到歌曲「{songName}」，请先查一下想买哪首歌。"
                if len(rows) > 1:
                    opts = "、".join(f"{r.get('authorName') or ''}《{r.get('songName')}》(id={r.get('id')})" for r in rows[:5])
                    return f"「{songName}」匹配到多首歌：{opts}。请向用户确认是哪一首，再用 musicId 调用。"
                target_id = int(rows[0].get("id"))
            elif len(ctx.last_music_ids) == 1:
                target_id = int(ctx.last_music_ids[0])
            elif len(ctx.last_music_ids) > 1:
                return "上一步查到多首歌，请告诉我要购买哪一首（歌曲名或 id）。"
            else:
                return "请告诉我要购买哪首单曲（歌曲名，或先让我查一下歌曲）。"

            sale_res = await pay.get_music_sale_info(target_id)
            if sale_res.status != "SUCCESS":
                return f"查询歌曲失败：{sale_res.msg or '歌曲不存在'}"
            sale = sale_res.data or {}
            song = str(sale.get("songName") or "")
            author = str(sale.get("authorName") or "")
            price_text = _fmt_money(sale.get("price"))
            if not sale.get("canBuy"):
                ctx.pending_music_order = None
                if int(sale.get("needVip") or 0) != 1:
                    return f"《{song}》是免费歌曲，无需购买，直接就能听。"
                return f"《{song}》暂不支持单曲购买。"

            # 已是会员 / 已购买：无需下单
            vip_info = (await pay.get_user_vip_info(user_id)).data or {}
            if vip_info.get("isVip"):
                ctx.pending_music_order = None
                return "您已是会员，可直接播放完整版，无需购买。"
            purchased_res = await pay.is_music_purchased(user_id, target_id)
            if (purchased_res.data or {}).get("isPurchased"):
                ctx.pending_music_order = None
                return f"你已购买过单曲《{song}》，无需重复购买，可以直接播放完整版。"

            if not confirmed:
                # 第一步：只写「待确认」上下文，不下单
                ctx.pending_music_order = {
                    "musicId": target_id, "songName": song, "price": sale.get("price"), "ts": now,
                }
                ctx.pending_music_pay = None
                ctx.tool_calls += 1
                lines = [f"确认购买单曲《{song}》吗？"]
                if author:
                    lines.append(f"- 歌手：{author}")
                lines.append(f"- 价格：{price_text} 元")
                lines.append("- 购买后永久有效，可反复播放完整版（不受会员到期影响）")
                lines.append("回复「确认」我就为你下单；回复「取消」则不购买。")
                logger.info(f"[agent-react] createMusicOrder(确认前) musicId={target_id} song={song} price={price_text}")
                return "\n".join(lines)

            # 第二步：真正下单 —— 必须校验「之前确实向用户确认过且歌曲一致且未过期」
            pending = ctx.pending_music_order
            if not pending:
                return ("还没有向用户确认过购买：请先调用 createMusicOrder(confirmed=false) 把歌曲/价格告诉用户，"
                        "等用户明确确认后再调用 createMusicOrder(confirmed=true)。")
            if now - float(pending.get("ts") or 0) > VIP_CONFIRM_TTL_SECONDS:
                ctx.pending_music_order = None
                return "这次确认已经超过 5 分钟失效了，请重新向用户确认购买。"
            if int(pending.get("musicId") or 0) != int(target_id):
                return "用户确认的歌曲与本次请求不一致，请重新向用户确认要购买哪首歌。"

            res = await pay.create_music_order(user_id, target_id)
            if res.status != "SUCCESS":
                return f"下单失败：{res.msg or '未知原因'}"
            data = res.data or {}
            ctx.pending_music_order = None
            ctx.last_music_order = {
                "orderNo": data.get("orderNo"), "musicId": target_id, "songName": data.get("songName") or song,
                "price": data.get("price"), "ts": now,
            }
            ctx.tool_calls += 1
            logger.info(f"[agent-react] createMusicOrder(已确认) -> orderNo={data.get('orderNo')} musicId={target_id}")
            return (f"已为你下单：订单号 {data.get('orderNo')}，单曲《{data.get('songName') or song}》，"
                    f"金额 {_fmt_money(data.get('price'))} 元，状态：待支付。回复「确认支付」我就为你支付。")
        except Exception as e:
            logger.error(f"[agent-react] createMusicOrder 失败: {e}", exc_info=True)
            return f"下单失败：{e}"

    @tool("payMusicOrder", args_schema=PayMusicOrderArgs)
    async def pay_music_order(orderNo: Optional[str] = None, confirmed: bool = False) -> str:
        """支付单曲订单（mock 支付，支付后永久拥有该单曲）。必须先 confirmed=false 向用户确认，用户明确确认后再 confirmed=true 才真正支付。"""
        try:
            from pay.services.pay_service import PayService
            pay = PayService(db)
            last_order = ctx.last_music_order or {}
            order_no = (orderNo or "").strip() or str(last_order.get("orderNo") or "")
            if not order_no:
                return "目前没有可支付的单曲订单：请先下单（createMusicOrder），拿到订单号后再支付。"
            order_meta = last_order if str(last_order.get("orderNo") or "") == order_no else {"orderNo": order_no}
            now = time.time()

            if not confirmed:
                ctx.pending_music_pay = {"orderNo": order_no, "ts": now}
                ctx.tool_calls += 1
                lines = [f"确认支付单曲订单 {order_no} 吗？"]
                if order_meta.get("songName"):
                    lines.append(f"- 单曲：《{order_meta.get('songName')}》")
                if order_meta.get("price") is not None:
                    lines.append(f"- 金额：{_fmt_money(order_meta.get('price'))} 元")
                lines.append("确认后我会调用 mock 支付，购买后永久有效。")
                return "\n".join(lines)

            pending_pay = ctx.pending_music_pay
            if not pending_pay:
                return ("还没有向用户确认过支付：请先调用 payMusicOrder(confirmed=false) 把订单号/金额告诉用户，"
                        "等用户明确确认后再调用 payMusicOrder(confirmed=true)。")
            if now - float(pending_pay.get("ts") or 0) > VIP_CONFIRM_TTL_SECONDS:
                ctx.pending_music_pay = None
                return "这次支付确认已经超过 5 分钟失效了，请重新向用户确认支付。"
            if str(pending_pay.get("orderNo")) != order_no:
                return "用户确认支付的订单与本次请求不一致，请重新向用户确认订单号。"

            res = await pay.pay_music_order(user_id, order_no)
            if res.status != "SUCCESS":
                return f"支付失败：{res.msg or '未知原因'}"
            data = res.data or {}
            ctx.pending_music_pay = None
            ctx.last_music_order = None
            ctx.tool_calls += 1
            logger.info(f"[agent-react] payMusicOrder(已确认) -> orderNo={order_no} musicId={data.get('musicId')}")
            song = data.get("songName") or order_meta.get("songName") or ""
            return f"支付成功！单曲《{song}》已购买，永久有效，现在可以播放完整版了。"
        except Exception as e:
            logger.error(f"[agent-react] payMusicOrder 失败: {e}", exc_info=True)
            return f"支付失败：{e}"

    return [query_vip_packages, get_user_vip_info, create_vip_order, pay_vip_order,
            create_music_order, pay_music_order]

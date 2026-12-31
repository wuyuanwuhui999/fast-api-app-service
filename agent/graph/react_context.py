"""ReAct 上下文（一次请求内的工具上下文 + 跨轮次持久化字段）。

工具间数据传递（避免让模型复述 id）：
    last_music_ids        上一步查询到的歌曲 id（addMusicToFavorite / shareMusicToCircle 可省略 musicIds）
    last_favorite_name    上一步创建（或操作）的收藏夹名（addMusicToFavorite 可省略 favoriteName）
    pending_vip_order     待用户确认的会员套餐下单（5 分钟有效）
    pending_vip_pay       待用户确认的会员套餐支付（5 分钟有效）
    last_vip_order        刚创建/待支付的会员套餐订单
    pending_music_order   待用户确认的单曲下单（5 分钟有效）
    pending_music_pay     待用户确认的单曲支付（5 分钟有效）
    last_music_order      刚创建/待支付的单曲订单
"""
from typing import Any, Dict, List, Optional


class ReActContext:
    """一次请求内的工具上下文（工具间数据传递 + <music> 标签收集）。"""

    def __init__(self) -> None:
        self.music_list: List[Dict[str, Any]] = []      # 供 <music> 标签输出
        self.last_music_ids: List[int] = []             # 上一步查询到的歌曲 id
        self.last_favorite_name: Optional[str] = None   # 上一步创建/操作的收藏夹名
        self.tool_calls: int = 0                        # 实际执行的工具次数（观测用）
        # ---- 会员购买：待确认上下文（跨轮次持久化，确认有效期内且套餐/订单一致才允许真正下单/支付）----
        self.pending_vip_order: Optional[Dict[str, Any]] = None   # 待用户确认的下单（packageId/packageName/price/durationDays/ts）
        self.pending_vip_pay: Optional[Dict[str, Any]] = None     # 待用户确认的支付（orderNo/packageName/price/ts）
        self.last_vip_order: Optional[Dict[str, Any]] = None      # 刚创建/待支付的订单（orderNo/packageName/price）
        # ---- 单曲购买：待确认上下文（跨轮次持久化，确认有效期内且歌曲/订单一致才允许真正下单/支付）----
        self.pending_music_order: Optional[Dict[str, Any]] = None  # 待用户确认的单曲下单（musicId/songName/price/ts）
        self.pending_music_pay: Optional[Dict[str, Any]] = None    # 待用户确认的单曲支付（orderNo/songName/price/ts）
        self.last_music_order: Optional[Dict[str, Any]] = None     # 刚创建/待支付的单曲订单（orderNo/musicId/songName/price）

    def snapshot(self) -> Dict[str, Any]:
        """跨轮次持久化的上下文（按 user_id + chat_id 存 MongoDB，下一轮请求时 restore）"""
        return {
            "last_music_ids": list(self.last_music_ids),
            "last_favorite_name": self.last_favorite_name,
            "pending_vip_order": self.pending_vip_order,
            "pending_vip_pay": self.pending_vip_pay,
            "last_vip_order": self.last_vip_order,
            "pending_music_order": self.pending_music_order,
            "pending_music_pay": self.pending_music_pay,
            "last_music_order": self.last_music_order,
        }

    def restore(self, data: Optional[Dict[str, Any]]) -> None:
        """恢复上一轮的工具上下文（上一轮查过的歌 / 操作过的收藏夹）"""
        if not data:
            return
        ids: List[int] = []
        for value in data.get("last_music_ids") or []:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
        self.last_music_ids = ids
        name = data.get("last_favorite_name")
        self.last_favorite_name = str(name) if name else None
        pending_order = data.get("pending_vip_order")
        self.pending_vip_order = dict(pending_order) if isinstance(pending_order, dict) else None
        pending_pay = data.get("pending_vip_pay")
        self.pending_vip_pay = dict(pending_pay) if isinstance(pending_pay, dict) else None
        last_order = data.get("last_vip_order")
        self.last_vip_order = dict(last_order) if isinstance(last_order, dict) else None
        pending_music_order = data.get("pending_music_order")
        self.pending_music_order = dict(pending_music_order) if isinstance(pending_music_order, dict) else None
        pending_music_pay = data.get("pending_music_pay")
        self.pending_music_pay = dict(pending_music_pay) if isinstance(pending_music_pay, dict) else None
        last_music_order = data.get("last_music_order")
        self.last_music_order = dict(last_music_order) if isinstance(last_music_order, dict) else None

    def remember_music(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        self.music_list = rows
        ids = []
        for r in rows:
            try:
                ids.append(int(r.get("id")))
            except (TypeError, ValueError):
                continue
        self.last_music_ids = ids

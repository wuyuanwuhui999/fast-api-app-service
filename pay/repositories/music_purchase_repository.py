"""单曲购买相关仓储（pay 模块）：已购权益写入/列表 + 歌曲售卖信息读取。

- 权益写入：INSERT IGNORE（唯一键 (user_id, music_id) 兜底幂等，重复支付不会多写一条）
- 已购列表：user_music_purchase LEFT JOIN music / music_order（多表查询 → 原生 SQL），
  歌曲已删除时用订单快照兜底
- 歌曲售卖信息：pay 模块不引入 music 模块的 ORM 模型，单表只读用原生 SQL
"""
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class MusicPurchaseRepository:
    def __init__(self, db: Session):
        self.db = db

    # ---------------- 已购权益（user_music_purchase） ----------------
    def insert_purchase(self, user_id: str, music_id: int, order_no: str, price) -> None:
        """写入已购权益（幂等：同一 (user_id, music_id) 已有记录时忽略，不报错）"""
        self.db.execute(
            text("""
                INSERT IGNORE INTO user_music_purchase (user_id, music_id, order_no, price, create_time)
                VALUES (:user_id, :music_id, :order_no, :price, NOW())
            """),
            {"user_id": user_id, "music_id": music_id, "order_no": order_no, "price": price},
        )

    def list_purchases(self, user_id: str, offset: int, limit: int) -> List[Dict[str, Any]]:
        """我的已购单曲（按购买时间倒序，分页）：歌曲信息取 music 最新值，歌曲已删则用订单快照"""
        rows = self.db.execute(
            text("""
                SELECT p.music_id,
                       COALESCE(m.song_name, o.song_name)     AS song_name,
                       COALESCE(m.author_name, o.author_name) AS author_name,
                       COALESCE(m.cover, o.cover)             AS cover,
                       p.price,
                       p.order_no,
                       p.create_time                          AS pay_time
                FROM user_music_purchase p
                LEFT JOIN music m ON m.id = p.music_id
                LEFT JOIN music_order o ON o.order_no = p.order_no
                WHERE p.user_id = :user_id
                ORDER BY p.create_time DESC, p.id DESC
                LIMIT :offset, :page_size
            """),
            {"user_id": user_id, "offset": offset, "page_size": limit},
        ).mappings().all()
        result = []
        for row in rows:
            item = dict(row)
            item["price"] = float(item["price"]) if item.get("price") is not None else None
            result.append(item)
        return result

    def count_purchases(self, user_id: str) -> int:
        count = self.db.execute(
            text("SELECT COUNT(*) FROM user_music_purchase WHERE user_id = :user_id"),
            {"user_id": user_id},
        ).scalar()
        return int(count or 0)

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()


class MusicItemRepository:
    """歌曲售卖信息（只读 music 表：歌名 / 歌手 / 封面 / 是否会员专享 / 单曲价格）。"""

    def __init__(self, db: Session):
        self.db = db

    def get_music(self, music_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.execute(
            text("""
                SELECT id, song_name, author_name, cover, need_vip, price
                FROM music
                WHERE id = :music_id
                LIMIT 1
            """),
            {"music_id": music_id},
        ).mappings().first()
        if not row:
            return None
        data = dict(row)
        try:
            data["price"] = float(data.get("price") or 0)
        except (TypeError, ValueError):
            data["price"] = 0.0
        return data

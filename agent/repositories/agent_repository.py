# agent/repositories/agent_repository.py
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, text
from typing import List, Optional, Dict, Any
from datetime import datetime
import logging
import re

from agent.schemas.agent_schema import ChatHistorySchema, ChatModelSchema

logger = logging.getLogger(__name__)


class AgentRepository:
    """Agent数据访问层"""

    def __init__(self, db: Session):
        self.db = db

    async def get_model_by_id(self, model_id: str) -> Optional[ChatModelSchema]:
        """根据模型ID获取模型配置（委托 common/repositories/model_config_repository.py，与 music 智能搜索同一入口）"""
        from common.repositories.model_config_repository import ModelConfigRepository
        return ModelConfigRepository(self.db).get_model_by_id(model_id)

    async def save_chat_history(self, chat_data: ChatHistorySchema) -> bool:
        """保存聊天记录到数据库"""
        try:
            from chat.models.chat_model import ChatHistory
            
            db_chat = ChatHistory(
                user_id=chat_data.user_id,
                tenant_id="music",  # 固定租户ID为 music（接口不再接收 tenantId）
                model_id=chat_data.model_id,
                files=chat_data.files,
                chat_id=chat_data.chat_id,
                prompt=chat_data.prompt,
                system_prompt=chat_data.system_prompt,
                think_content=chat_data.think_content,
                response_content=chat_data.response_content,
                content=chat_data.content,
                create_time=datetime.now()
            )
            
            self.db.add(db_chat)
            self.db.commit()
            logger.info(f"聊天记录保存成功: user_id={chat_data.user_id}, chat_id={chat_data.chat_id}")
            return True
        except Exception as e:
            self.db.rollback()
            logger.error(f"保存聊天记录失败: {str(e)}", exc_info=True)
            return False

    # ==================== 会话列表 / 会话详情（chat_history，只查 tenant_id='music'） ====================
    # 一行 chat_history = 一轮对话（prompt + content），多轮通过 chat_id 归为同一会话；
    # 会话列表按 chat_id 分组（每个会话一条：标题=首条 prompt、最后对话时间、轮次数），
    # 会话详情按 chat_id 返回该会话的多轮对话（按时间正序），两个接口都是分页的。

    async def get_chat_session_list(self, user_id: str, offset: int = 0, limit: int = 10) -> List[Dict[str, Any]]:
        """会话列表（按 chat_id 分组，每个会话一条），按最后对话时间倒序分页"""
        try:
            rows = self.db.execute(text("""
                WITH session_rank AS (
                    SELECT chat_id,
                           prompt,
                           ROW_NUMBER() OVER (PARTITION BY chat_id ORDER BY create_time DESC, id DESC) AS rn_desc,
                           COUNT(*) OVER (PARTITION BY chat_id) AS turn_count,
                           FIRST_VALUE(prompt) OVER (PARTITION BY chat_id ORDER BY create_time ASC, id ASC) AS first_prompt,
                           MAX(create_time) OVER (PARTITION BY chat_id) AS last_time
                    FROM chat_history
                    WHERE user_id = :uid AND tenant_id = 'music' AND chat_id IS NOT NULL AND chat_id <> ''
                )
                SELECT chat_id AS chatId,
                       first_prompt AS firstPrompt,
                       prompt AS lastPrompt,
                       last_time AS lastTime,
                       turn_count AS turnCount
                FROM session_rank
                WHERE rn_desc = 1
                ORDER BY last_time DESC, chat_id DESC
                LIMIT :limit OFFSET :offset
            """), {"uid": user_id, "limit": limit, "offset": offset}).mappings().all()

            sessions: List[Dict[str, Any]] = []
            for row in rows:
                first_prompt = row["firstPrompt"] or ""
                # 标题取该会话首条提问，超过 20 个字截断
                title = (first_prompt[:20] + "…") if len(first_prompt) > 20 else first_prompt
                sessions.append({
                    "chatId": row["chatId"],
                    "title": title or "新会话",
                    "lastPrompt": row["lastPrompt"] or "",
                    "lastTime": row["lastTime"].strftime("%Y-%m-%d %H:%M:%S") if row["lastTime"] else None,
                    "turnCount": int(row["turnCount"] or 0),
                })
            return sessions
        except Exception as e:
            logger.error(f"查询会话列表失败: {str(e)}")
            return []

    async def get_chat_session_count(self, user_id: str) -> int:
        """会话总数（按 chat_id 去重计数，total 是会话数不是消息条数）"""
        try:
            count = self.db.execute(text("""
                SELECT COUNT(DISTINCT chat_id) FROM chat_history
                WHERE user_id = :uid AND tenant_id = 'music' AND chat_id IS NOT NULL AND chat_id <> ''
            """), {"uid": user_id}).scalar()
            return int(count or 0)
        except Exception as e:
            logger.error(f"查询会话总数失败: {str(e)}")
            return 0

    async def get_chat_history_detail(
            self,
            user_id: str,
            chat_id: str,
            offset: int = 0,
            limit: int = 20
    ) -> List[Dict[str, Any]]:
        """某个会话的多轮对话（按 create_time 正序，同一秒内用 id 兜底）"""
        try:
            rows = self.db.execute(text("""
                SELECT id, user_id, files, chat_id, prompt, content, model_id, create_time
                FROM chat_history
                WHERE user_id = :uid AND chat_id = :chat_id AND tenant_id = 'music'
                ORDER BY create_time ASC, id ASC
                LIMIT :limit OFFSET :offset
            """), {"uid": user_id, "chat_id": chat_id, "limit": limit, "offset": offset}).mappings().all()
            return [
                {
                    "id": row["id"],
                    "userId": row["user_id"],
                    "files": row["files"],
                    "chatId": row["chat_id"],
                    "prompt": row["prompt"],
                    "content": row["content"],
                    "modelId": row["model_id"],
                    "createTime": row["create_time"].strftime("%Y-%m-%d %H:%M:%S") if row["create_time"] else None,
                }
                for row in rows
            ]
        except Exception as e:
            logger.error(f"查询会话详情失败: {str(e)}")
            return []

    async def get_chat_history_detail_count(self, user_id: str, chat_id: str) -> int:
        """某个会话的轮次数"""
        try:
            count = self.db.execute(text("""
                SELECT COUNT(*) FROM chat_history
                WHERE user_id = :uid AND chat_id = :chat_id AND tenant_id = 'music'
            """), {"uid": user_id, "chat_id": chat_id}).scalar()
            return int(count or 0)
        except Exception as e:
            logger.error(f"查询会话轮次数失败: {str(e)}")
            return 0

    async def execute_music_query(
            self,
            sql_condition: str,
            keyword: str,
            limit: int = 20,
            user_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """执行大模型生成的音乐查询条件。

        SQL 拼装统一走 common/services/music_sql_builder.py（与 music 智能搜索同一份实现）：
        固定 FROM music，并补上 music_like / music_favorite_list / music_play_stat 的 JOIN，
        这样提示词里让模型引用的收藏/点赞条件也能正常执行。

        Args:
            sql_condition: SQL WHERE 条件（可含 :keyword / :user_id 占位符）
            keyword: 搜索关键词
            limit: 最大返回数量
            user_id: 当前用户ID（收藏/点赞状态绑定用）
        """
        try:
            from common.services.music_sql_builder import build_music_select_sql

            full_sql = build_music_select_sql(sql_condition)
            params = {
                "keyword": f"%{keyword}%",
                "user_id": user_id or "",
                "limit": limit,
            }
            logger.info(f"[execute_music_query] condition={sql_condition} | keyword={keyword} | user_id={user_id}")

            result = self.db.execute(text(full_sql), params)
            rows = [dict(row) for row in result.mappings().all()]
            return self._decorate_music_rows(rows, user_id)
        except Exception as e:
            logger.error(f"音乐查询失败: {str(e)}", exc_info=True)
            return []

    def _decorate_music_rows(self, rows: List[Dict[str, Any]], user_id: Optional[str]) -> List[Dict[str, Any]]:
        """音乐查询结果的统一后处理：非会员 VIP 掩码 + <music> 标签用的驼峰 key。"""
        if not rows:
            return rows

        # 非会员且未购买：会员专享歌曲不下发完整播放地址（local_play_url 置 None，试听地址在 local_preview_url）
        try:
            from common.repositories.user_music_purchase_repository import UserMusicPurchaseRepository
            from common.repositories.user_vip_repository import UserVipRepository
            from music.utils.vip_mask import collect_vip_music_ids, mask_music_list
            vip_ids = collect_vip_music_ids(rows)
            if vip_ids and not UserVipRepository(self.db).is_vip(user_id):
                # 已购买的会员专享歌（永久有效）也不屏蔽
                purchased = UserMusicPurchaseRepository(self.db).get_purchased_music_ids(user_id, vip_ids)
                mask_music_list(rows, False, purchased)
        except Exception as e:
            logger.warning(f"agent 结果 VIP 屏蔽失败，按非会员处理: {str(e)}")
            for r in rows:
                if int(r.get("need_vip") or 0) == 1:
                    r["local_play_url"] = None
                    r["is_preview"] = True

        # <music> 标签统一用驼峰 key（与音乐模块接口返回一致）
        for r in rows:
            r["localPlayUrl"] = r.get("local_play_url")
            r["localPreviewUrl"] = r.get("local_preview_url")
            r["isLike"] = r.get("is_like")
            r["isFavorite"] = r.get("is_favorite")
            if r.get("is_preview"):
                r["isPreview"] = True
        return rows

    async def search_music_by_keyword(self, keyword: str, limit: int = 10,
                                      user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """ReAct 工具 queryMusic 用：按关键词模糊查歌（歌名 / 歌手 / 专辑 / 标签 / 分类），SQL 由服务端拼装。

        SQL 不走大模型，避免把 % 通配符、表名写得乱七八糟；排序与掩码复用 music 智能搜索同一套。
        """
        try:
            from common.services.music_sql_builder import build_music_select_sql

            kw = (keyword or "").strip()
            if not kw:
                return []
            condition = (
                "(music.song_name LIKE :keyword OR music.author_name LIKE :keyword "
                "OR music.album_name LIKE :keyword OR music.label LIKE :keyword "
                "OR EXISTS (SELECT 1 FROM music_category_relation mcr "
                "JOIN music_category mc ON mc.id = mcr.category_id "
                "WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword OR mc.classify LIKE :keyword)))"
            )
            full_sql = build_music_select_sql(condition)
            rows = [dict(r) for r in self.db.execute(
                text(full_sql),
                {"keyword": f"%{kw}%", "user_id": user_id or "", "limit": limit},
            ).mappings().all()]
            logger.info(f"[agent_repository] 关键词查歌: keyword={kw}, limit={limit}, 命中={len(rows)}")
            return self._decorate_music_rows(rows, user_id)
        except Exception as e:
            logger.error(f"关键词查歌失败: {str(e)}", exc_info=True)
            return []

    async def get_pending_vip_order(self, user_id: str) -> Optional[Dict[str, Any]]:
        """查询用户是否已有待支付会员订单（vip_order.pay_status = 0），有则返回 orderNo/packageName/price。

        会员工具 createVipOrder 用：同一用户已有待支付订单时不再重复下单，提示先去支付。
        """
        try:
            row = self.db.execute(
                text("""
                    SELECT order_no AS orderNo, package_name AS packageName, price
                    FROM vip_order
                    WHERE user_id = :user_id AND pay_status = 0
                    ORDER BY id DESC
                    LIMIT 1
                """),
                {"user_id": user_id}
            ).mappings().first()
            return dict(row) if row else None
        except Exception as e:
            logger.error(f"查询待支付会员订单失败: {str(e)}", exc_info=True)
            return None

    async def get_user_like_status(self, user_id: str, music_id: int) -> int:
        """获取用户对音乐的点赞状态"""
        try:
            from sqlalchemy import text
            
            result = self.db.execute(
                text("SELECT COUNT(*) FROM music_like WHERE user_id = :user_id AND music_id = :music_id"),
                {"user_id": user_id, "music_id": music_id}
            )
            count = result.scalar()
            return 1 if count and count > 0 else 0
        except Exception as e:
            logger.error(f"查询点赞状态失败: {str(e)}")
            return 0

    async def get_user_favorite_status(self, user_id: str, music_id: int) -> int:
        """获取用户对音乐的收藏状态"""
        try:
            from sqlalchemy import text
            
            result = self.db.execute(
                text("""
                    SELECT COUNT(*) FROM music_favorite_list fl
                    JOIN music_favorite_directory fd ON fl.favorite_id = fd.id
                    WHERE fd.user_id = :user_id AND fl.music_id = :music_id
                """),
                {"user_id": user_id, "music_id": music_id}
            )
            count = result.scalar()
            return 1 if count and count > 0 else 0
        except Exception as e:
            logger.error(f"查询收藏状态失败: {str(e)}")
            return 0
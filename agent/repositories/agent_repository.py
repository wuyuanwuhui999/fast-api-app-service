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
                tenant_id=chat_data.tenant_id or "music",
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

    async def get_chat_history(
            self,
            user_id: str,
            offset: int = 0,
            limit: int = 10
    ) -> List[Dict[str, Any]]:
        """获取用户的聊天历史记录"""
        try:
            from chat.models.chat_model import ChatHistory
            
            query = self.db.query(
                ChatHistory.id,
                ChatHistory.user_id,
                ChatHistory.files,
                ChatHistory.chat_id,
                ChatHistory.prompt,
                ChatHistory.content,
                ChatHistory.model_id,
                ChatHistory.create_time
            ).filter(
                ChatHistory.user_id == user_id,
                ChatHistory.tenant_id == "music"
            ).order_by(
                desc(ChatHistory.create_time)
            ).offset(offset).limit(limit)
            
            results = query.all()
            
            return [
                {
                    "id": row[0],
                    "user_id": row[1],
                    "files": row[2],
                    "chat_id": row[3],
                    "prompt": row[4],
                    "content": row[5],
                    "model_id": row[6],
                    "create_time": row[7].strftime("%Y-%m-%d %H:%M:%S") if row[7] else None
                }
                for row in results
            ]
        except Exception as e:
            logger.error(f"查询聊天历史失败: {str(e)}")
            return []

    async def get_chat_history_count(self, user_id: str) -> int:
        """获取用户的聊天历史记录总数"""
        try:
            from chat.models.chat_model import ChatHistory
            
            count = self.db.query(func.count(ChatHistory.id)).filter(
                ChatHistory.user_id == user_id,
                ChatHistory.tenant_id == "music"
            ).scalar()
            return count or 0
        except Exception as e:
            logger.error(f"查询聊天历史总数失败: {str(e)}")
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
            if not rows:
                return rows

            # 非会员：会员专享歌曲不下发完整播放地址（playUrl / localPlayUrl 都换成试听地址）
            try:
                from music.repositories.music_user_vip_repository import MusicUserVipRepository
                from music.utils.vip_mask import mask_music_list
                if not any(int(r.get("need_vip") or 0) == 1 for r in rows):
                    return rows
                if MusicUserVipRepository(self.db).is_vip(user_id):
                    return rows
                preview_by_id = {r.get("id"): r.get("local_preview_url") for r in rows}
                mask_music_list(rows, False)
                for r in rows:
                    if int(r.get("need_vip") or 0) == 1:
                        preview = preview_by_id.get(r.get("id"))
                        r["playUrl"] = preview if preview else None
                        r["isPreview"] = True
            except Exception as e:
                logger.warning(f"agent 结果 VIP 屏蔽失败，按非会员处理: {str(e)}")
                for r in rows:
                    if int(r.get("need_vip") or 0) == 1:
                        r["playUrl"] = None
                        r["local_play_url"] = None
                        r["isPreview"] = True
            return rows
        except Exception as e:
            logger.error(f"音乐查询失败: {str(e)}", exc_info=True)
            return []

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
import asyncio
import uuid
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Optional, AsyncGenerator, Any, List, Dict

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session
from langchain_openai import ChatOpenAI
from langchain_ollama import ChatOllama

from common.config.common_database import get_db, SessionLocal
from common.utils.result_util import ResultUtil
from agent.repositories.agent_repository import AgentRepository
from agent.schemas.agent_schema import AgentParamsEntity, ChatHistorySchema, ChatModelSchema, MusicSchema
from agent.services.llm_logger import log_model_instance
import os
from pymongo import MongoClient

logger = logging.getLogger(__name__)

# ==================== 会话记忆（MongoDB） ====================
# 会话上下文（对话记忆）存 MongoDB：库 chat / 集合 chat_memory，
# 通过 update_time 字段 + TTL 索引实现 180 天过期；MySQL 的 chat_history 仍保留双写。
MONGODB_HOST = os.getenv("MONGODB_HOST", "localhost")
MONGODB_PORT = int(os.getenv("MONGODB_PORT", "27017"))
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "chat")
AGENT_MEMORY_COLLECTION = "chat_memory"
AGENT_MEMORY_TTL_SECONDS = 180 * 24 * 3600
AGENT_MEMORY_MAX_MESSAGES = 20

# 全局 MongoDB 客户端（懒连接：首个操作时才真正建立连接）
_mongo_client = MongoClient(MONGODB_HOST, MONGODB_PORT, serverSelectionTimeoutMS=3000)
_agent_memory_collection = _mongo_client[MONGODB_DATABASE][AGENT_MEMORY_COLLECTION]


class AgentService:
    """Agent服务业务逻辑层"""

    # <music> 标签内的字段（与音乐模块接口返回的音乐对象同名，前端可复用同一类型）
    MUSIC_TAG_FIELDS = ("id", "songName", "authorName", "albumName", "cover", "localPlayUrl", "localPreviewUrl",
                        "label", "isLike", "isFavorite", "duration", "needVip", "isPreview")

    # ReAct 正常结束但没有给出回答时的统一回复
    APOLOGY_TEXT = "抱歉，我只能回答与音乐相关的问题。请尝试询问关于歌曲、歌手、专辑或音乐标签的问题。"
    # 模型不支持原生 tool calling（如 gemma4 系）时的提示（不再回落到旧路径）
    TOOL_UNSUPPORTED_TEXT = ("当前模型不支持工具调用（tool calling），无法完成这类请求。"
                             "请换用支持 tool calling 的模型（如 deepseek-v4-flash、qwen-plus）后再试。")
    # ReAct 图执行异常且未执行任何工具时的通用提示
    REACT_ERROR_TEXT = "抱歉，处理请求时出现异常，请稍后重试。"

    def __init__(self, db: Session = Depends(get_db)):
        self.agent_repository = AgentRepository(db)
        self.mongo_agent_memory = _agent_memory_collection
        # 幂等创建 TTL 索引（180 天过期，已存在则跳过）
        try:
            self.mongo_agent_memory.create_index("update_time", expireAfterSeconds=AGENT_MEMORY_TTL_SECONDS)
        except Exception as e:
            logger.warning(f"[AgentService] 创建 MongoDB TTL 索引失败: {e}")
        self.db = db

    @staticmethod
    def get_history_key(user_id: str, chat_id: str) -> str:
        """会话记忆在 MongoDB 中的文档 _id"""
        return f"agent_history:{user_id}:{chat_id}"

    def _get_agent_history_from_mongo(self, key: str) -> Optional[str]:
        """从 MongoDB 读取会话上下文（返回 JSON 字符串，不存在则返回 None）"""
        try:
            doc = self.mongo_agent_memory.find_one({"_id": key})
            if doc:
                return doc.get("messages")
        except Exception as e:
            logger.error(f"[AgentService] 从 MongoDB 读取会话失败: {e}")
        return None

    def _save_agent_history_to_mongo(self, key: str, user_id: str, chat_id: str, messages_json: str):
        """保存会话上下文到 MongoDB（upsert，TTL 由 update_time 索引控制）"""
        try:
            self.mongo_agent_memory.update_one(
                {"_id": key},
                {"$set": {
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "messages": messages_json,
                    "update_time": datetime.utcnow(),
                }},
                upsert=True,
            )
        except Exception as e:
            logger.error(f"[AgentService] 保存会话到 MongoDB 失败: {e}")

    def load_agent_history(self, user_id: str, chat_id: str) -> List[tuple]:
        """读取历史会话上下文，返回 [(role, content), ...]（无历史或解析失败返回空列表）"""
        key = self.get_history_key(user_id, chat_id)
        raw = self._get_agent_history_from_mongo(key)
        if not raw:
            return []
        try:
            loaded = json.loads(raw)
            history = [(item[0], item[1]) for item in loaded if isinstance(item, (list, tuple)) and len(item) == 2]
            logger.info(f"[AgentService] 已从 MongoDB 加载历史会话: key={key}, 消息数={len(history)}")
            return history
        except Exception as e:
            logger.warning(f"[AgentService] 解析 MongoDB 会话上下文失败: {e}")
            return []

    def append_and_save_agent_history(
            self,
            user_id: str,
            chat_id: str,
            history: List[tuple],
            prompt: str,
            reply: str
    ) -> None:
        """把本轮问答追加到会话上下文并写入 MongoDB（最多保留最近 N 条）"""
        try:
            updated = list(history) + [("human", prompt), ("ai", reply)]
            if len(updated) > AGENT_MEMORY_MAX_MESSAGES:
                updated = updated[-AGENT_MEMORY_MAX_MESSAGES:]
            key = self.get_history_key(user_id, chat_id)
            self._save_agent_history_to_mongo(
                key, user_id, chat_id, json.dumps(updated, ensure_ascii=False)
            )
            logger.info(f"[AgentService] 会话已保存到 MongoDB: key={key}, 消息数={len(updated)}")
        except Exception as e:
            logger.error(f"[AgentService] 保存会话上下文失败: {e}")

    async def chat_stream(
            self,
            user_id: str,
            chat_params: AgentParamsEntity
    ) -> AsyncGenerator[str, None]:
        """
        Agent 对话（HTTP 流式）：逐个分片产出文本，结尾 [completed]

        Args:
            user_id: 用户ID（由网关验证后传递）
            chat_params: 聊天参数
        """
        logger.info(f"[AgentService] ========== 开始处理聊天请求 ==========")
        logger.info(
            f"[AgentService] WS请求参数: user_id={user_id}, chatId={chat_params.chatId}, "
            f"modelId={chat_params.modelId}, "
            f"tenant_id={chat_params.tenant_id}, showThink={chat_params.showThink}"
        )
        logger.info(f"[AgentService] 用户prompt(全文)={chat_params.prompt}")

        # 创建聊天记录实体
        chat_entity = ChatHistorySchema(
            user_id=user_id,
            tenant_id="music",  # 固定租户ID为music
            model_id=chat_params.modelId,
            files=None,
            chat_id=chat_params.chatId,
            prompt=chat_params.prompt,
            system_prompt=None,
            think_content=None,
            response_content=None,
            content=""
        )

        try:
            # 1. 从数据库获取模型配置
            model_config = await self.agent_repository.get_model_by_id(chat_params.modelId)
            if not model_config:
                logger.error(f"[AgentService] 未找到模型配置: {chat_params.modelId}")
                yield f"Error: 未找到模型配置 {chat_params.modelId}"
                yield "[completed]"
                return

            logger.info(f"[AgentService] 获取到模型配置: id={model_config.id}, type={model_config.type}, model_name={model_config.model_name}")

            # 2. 读取历史会话上下文（MongoDB），用于多轮对话
            history = self.load_agent_history(user_id, chat_params.chatId)

            # 3. 优先走 ReAct 多工具调用（langgraph + 原生 tool calling：bind_tools + ToolNode）
            #    一句话里可以连续调用多个工具（创建收藏夹 -> 查询歌曲 -> 加入收藏夹），最多 MAX_TOOL_STEPS 步；
            #    过程中实时吐出「正在调用工具 / 工具结果」进度，最终回答再分片流式返回
            holder: Dict[str, Any] = {}
            final_text = ""
            react_error = ""
            try:
                async for piece in self._react_stream(model_config, chat_params, user_id, history, holder):
                    yield piece
                final_text = holder.get("final_text") or ""
            except Exception as e:
                react_error = str(e)
                logger.warning(f"[AgentService] ReAct 多工具调用异常: {react_error}", exc_info=True)
                final_text = holder.get("final_text") or ""

            if not final_text:
                react_ctx = holder.get("ctx")
                if react_ctx is not None and getattr(react_ctx, "tool_calls", 0) > 0:
                    # 已经执行过工具（创建/删除/添加等写操作可能已生效）：不能重试，明确告知用户先确认
                    logger.warning(
                        f"[AgentService] ReAct 中途失败且已执行 {react_ctx.tool_calls} 次工具，"
                        f"不再重试（避免重复执行已完成的操作）"
                    )
                    final_text = "抱歉，本次操作处理过程中出现异常，已经执行的部分可能已生效，请先刷新确认后再重试。"
                else:
                    # 未执行任何工具：不再回落旧路径。模型不支持 tool calling 时给明确提示，其它异常给通用提示
                    low = react_error.lower()
                    if "tool" in low and any(k in low for k in ("not support", "unsupported", "does not support")):
                        logger.warning(f"[AgentService] 当前模型不支持 tool calling: {react_error}")
                        final_text = self.TOOL_UNSUPPORTED_TEXT
                    else:
                        logger.warning(f"[AgentService] ReAct 未执行任何工具即失败: {react_error}")
                        final_text = self.REACT_ERROR_TEXT
                chunk_size = 50
                for idx in range(0, len(final_text), chunk_size):
                    yield final_text[idx:idx + chunk_size]
                    await asyncio.sleep(0.01)
            response_text = final_text

            # 7. 会话上下文写入 MongoDB（MySQL chat_history 仍保留双写）
            self.append_and_save_agent_history(
                user_id, chat_params.chatId, history, chat_params.prompt, response_text
            )

            # 发送完成标识
            yield "[completed]"

            # 8. 保存聊天记录（MySQL）
            chat_entity.content = response_text
            chat_entity.response_content = response_text
            chat_entity.create_time = datetime.now()

            asyncio.create_task(self.save_chat_history_async(chat_entity))

        except Exception as e:
            logger.error(f"[AgentService] chat_stream error: {str(e)}", exc_info=True)
            yield f"Error occurred: {str(e)}"
            yield "[completed]"

    async def _react_stream(
            self,
            model_config: ChatModelSchema,
            chat_params: AgentParamsEntity,
            user_id: str,
            history: Optional[List[tuple]],
            holder: Dict[str, Any]
    ) -> AsyncGenerator[str, None]:
        """ReAct 多工具调用 + 流式反馈（langgraph astream）。

        - 模型自己决定调用哪些工具、按什么顺序、调几次（最多 MAX_TOOL_STEPS 步）
        - 工具间数据传递在服务端 ReActContext 里（上一批歌曲 id / 上一步的收藏夹名），不让模型复述 id
        - 跨轮次：本轮开始前从 MongoDB 恢复上一轮的工具上下文（「把刚才那些歌加到 xx 收藏夹」靠它），结束时回写
        - 流式反馈：每步工具调用前吐出「正在调用工具：xxx」，工具执行完吐出「· 工具名 → 结果摘要」，
          最后把最终回答（含 <music> 标签）分片吐出
        - holder 回填：final_text（最终回答，写会话历史用）、ctx（ReActContext，含 tool_calls 计数）
        """
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        from agent.graph.react_agent import (
            MAX_TOOL_STEPS,
            ReActContext,
            build_history_messages,
            build_react_graph,
            build_react_system_prompt,
            build_react_tools,
        )

        chat_model = await self._create_chat_model(model_config, chat_params.showThink)
        if chat_model is None:
            return

        ctx = ReActContext()
        # 跨轮次恢复工具上下文（上一轮查过的歌 / 操作过的收藏夹）
        ctx.restore(self.load_react_context(user_id, chat_params.chatId))
        holder["ctx"] = ctx
        if ctx.last_music_ids or ctx.last_favorite_name:
            logger.info(
                f"[AgentService] ReAct 恢复上一轮工具上下文: last_music_ids={len(ctx.last_music_ids)} 首, "
                f"last_favorite_name={ctx.last_favorite_name}"
            )

        tools = build_react_tools(ctx, self.agent_repository, self.db, user_id)
        graph = build_react_graph(
            chat_model, tools, build_react_system_prompt(user_id),
            model_config=model_config, show_think=chat_params.showThink,
        )

        messages = build_history_messages(history)
        messages.append(HumanMessage(content=chat_params.prompt))

        started = time.perf_counter()
        logger.info(f"[AgentService] ReAct 开始: user_id={user_id}, model={getattr(model_config, 'model_name', None)}, "
                    f"工具数={len(tools)}, 历史消息数={len(history or [])}")

        final_text = ""
        async for update in graph.astream(
                {"messages": messages},
                config={"recursion_limit": 2 * MAX_TOOL_STEPS + 4},
                stream_mode="updates",
        ):
            if not isinstance(update, dict):
                continue
            for node, delta in update.items():
                node_messages = (delta or {}).get("messages") or []
                if node == "agent":
                    for message in node_messages:
                        if not isinstance(message, AIMessage):
                            continue
                        tool_calls = getattr(message, "tool_calls", None) or []
                        if tool_calls:
                            names = "、".join(str(call.get("name")) for call in tool_calls)
                            yield f"正在调用工具：{names}\n"
                        else:
                            text = self._content_text(message)
                            if text:
                                final_text = text
                elif node == "tools":
                    for message in node_messages:
                        if isinstance(message, ToolMessage):
                            name = getattr(message, "name", None) or "工具"
                            content = str(getattr(message, "content", "") or "").strip()
                            # 查歌类工具的进度行只显示「找到 N 首歌」：歌曲清单由 <music> 表格展示，避免重复
                            display = content
                            if name in ("queryMusic", "searchMusicBySqlCondition") and content.startswith("找到 "):
                                display = content.split("：")[0] + "（歌曲清单见下方表格）"
                            yield f"· {name} → {display[:200]}\n"

        if not final_text:
            final_text = self.APOLOGY_TEXT
        # 查询过歌曲 -> 末尾追加 <music> 标签（服务端确定性生成，前端据此渲染音乐卡片）
        if ctx.music_list:
            final_text += self._format_music_tag(ctx.music_list)

        holder["final_text"] = final_text
        # 上下文回写 MongoDB：下一轮「把刚才那些歌…」还能用
        self.save_react_context(user_id, chat_params.chatId, ctx.snapshot())

        logger.info(f"[AgentService] ReAct 完成: 工具调用 {ctx.tool_calls} 次, 命中歌曲 {len(ctx.music_list)} 首, "
                    f"耗时 {(time.perf_counter() - started) * 1000:.0f}ms")

        chunk_size = 50
        for idx in range(0, len(final_text), chunk_size):
            yield final_text[idx:idx + chunk_size]
            await asyncio.sleep(0.01)

    @staticmethod
    def _content_text(message: Any) -> str:
        """取 AI 消息的纯文本内容（兼容多模态/分段 content）"""
        content = getattr(message, "content", "")
        if isinstance(content, list):
            content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        return content.strip() if isinstance(content, str) else ""

    # ==================== ReAct 工具上下文（跨轮次持久化） ====================

    @staticmethod
    def get_react_context_key(user_id: str, chat_id: str) -> str:
        """ReAct 工具上下文在 MongoDB 里的文档 _id（与会话历史同集合，共用 TTL 索引）"""
        return f"agent_context:{user_id}:{chat_id}"

    def load_react_context(self, user_id: str, chat_id: str) -> Dict[str, Any]:
        """读取上一轮的工具上下文（不存在/读取失败返回空 dict）"""
        try:
            doc = self.mongo_agent_memory.find_one({"_id": self.get_react_context_key(user_id, chat_id)})
            if not doc:
                return {}
            return {
                "last_music_ids": doc.get("last_music_ids") or [],
                "last_favorite_name": doc.get("last_favorite_name"),
                "pending_vip_order": doc.get("pending_vip_order"),
                "pending_vip_pay": doc.get("pending_vip_pay"),
                "last_vip_order": doc.get("last_vip_order"),
                # 单曲购买：待确认的下单/支付、刚创建的单曲订单（跨轮次确认用）
                "pending_music_order": doc.get("pending_music_order"),
                "pending_music_pay": doc.get("pending_music_pay"),
                "last_music_order": doc.get("last_music_order"),
            }
        except Exception as e:
            logger.warning(f"[AgentService] 读取 ReAct 工具上下文失败: {e}")
            return {}

    def save_react_context(self, user_id: str, chat_id: str, snapshot: Dict[str, Any]) -> None:
        """保存本轮结束后的工具上下文（upsert）"""
        try:
            self.mongo_agent_memory.update_one(
                {"_id": self.get_react_context_key(user_id, chat_id)},
                {"$set": {
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "last_music_ids": list(snapshot.get("last_music_ids") or []),
                    "last_favorite_name": snapshot.get("last_favorite_name"),
                    # 会员购买：待确认的下单/支付、刚创建的订单（跨轮次确认用）
                    "pending_vip_order": snapshot.get("pending_vip_order"),
                    "pending_vip_pay": snapshot.get("pending_vip_pay"),
                    "last_vip_order": snapshot.get("last_vip_order"),
                    # 单曲购买：待确认的下单/支付、刚创建的单曲订单（跨轮次确认用）
                    "pending_music_order": snapshot.get("pending_music_order"),
                    "pending_music_pay": snapshot.get("pending_music_pay"),
                    "last_music_order": snapshot.get("last_music_order"),
                    "update_time": datetime.utcnow(),
                }},
                upsert=True,
            )
        except Exception as e:
            logger.warning(f"[AgentService] 保存 ReAct 工具上下文失败: {e}")

    def _format_music_tag(self, music_list: List[Dict[str, Any]]) -> str:
        """把 SQL 查询结果以 JSON 列表放进 <music></music> 标签，供前端解析生成音乐列表。

        - SQL 已给下划线字段起驼峰别名（SELECT song_name AS songName ...），行内字段本身就是驼峰，直接取用
        - 无数据（空列表）时返回空串 —— 调用方拼接到响应末尾，因此「查不到数据就不输出 <music> 标签」
        - 字段与音乐模块接口（getMusicList 等）返回的音乐对象保持一致，前端可复用同一个类型
        """
        if not music_list:
            return ""

        def _need_vip(m: Dict[str, Any]) -> int:
            raw = m.get("needVip", m.get("need_vip"))
            try:
                return 1 if int(raw or 0) == 1 else 0
            except (TypeError, ValueError):
                return 0

        items = []
        for music in music_list:
            item = {field: music.get(field) for field in self.MUSIC_TAG_FIELDS}
            item["needVip"] = _need_vip(music)
            # 下划线 key 兜底（SQL 结果里是 need_vip / is_like / is_favorite / local_play_url 这类）
            if item.get("localPlayUrl") is None:
                item["localPlayUrl"] = music.get("local_play_url")
            if item.get("localPreviewUrl") is None:
                item["localPreviewUrl"] = music.get("local_preview_url")
            if item.get("isLike") is None:
                item["isLike"] = music.get("is_like")
            if item.get("isFavorite") is None:
                item["isFavorite"] = music.get("is_favorite")
            if item.get("isPreview") is None:
                item["isPreview"] = music.get("is_preview")
            items.append(item)

        try:
            tag = "<music>" + json.dumps(items, ensure_ascii=False) + "</music>"
            logger.info(f"[AgentService] 输出 <music> 标签: {len(items)} 首音乐")
            return tag
        except Exception as e:
            logger.error(f"[AgentService] 生成 <music> 标签失败: {str(e)}")
            return ""

    async def _create_chat_model(self, model_config: ChatModelSchema, show_think: bool) -> Any:
        """根据模型配置创建对应的聊天模型实例（委托 common/services/llm_service.py）"""
        from common.services.llm_service import create_chat_model
        model = create_chat_model(model_config, show_think=show_think)
        if model is not None:
            log_model_instance(model, stage="_create_chat_model")
        return model

    async def save_chat_history_async(self, chat_entity: ChatHistorySchema):
        """异步保存聊天记录（MySQL 双写）。

        注意：必须用独立的 SessionLocal，不能用请求作用域的 self.agent_repository ——
        请求结束后请求级 Session 会被回收，后台任务再写就会失败丢记录。
        """
        db = SessionLocal()
        try:
            success = await AgentRepository(db).save_chat_history(chat_entity)
            if success:
                logger.info(f"[AgentService] 聊天记录保存成功(MySQL): user_id={chat_entity.user_id}, chat_id={chat_entity.chat_id}")
            else:
                logger.error("保存聊天记录返回False")
        except Exception as e:
            logger.error(f"后台保存聊天记录失败: {str(e)}", exc_info=True)
        finally:
            db.close()

    async def get_chat_session_list(
            self,
            user_id: str,
            page_num: int = 1,
            page_size: int = 10
    ) -> Dict[str, Any]:
        """会话列表（按 chat_id 分组：每个会话一条，分页；total 为会话数）"""
        try:
            offset = (page_num - 1) * page_size
            session_list = await self.agent_repository.get_chat_session_list(
                user_id=user_id,
                offset=offset,
                limit=page_size
            )
            total = await self.agent_repository.get_chat_session_count(user_id)

            return ResultUtil.success(data=session_list, total=total).model_dump()
        except Exception as e:
            logger.error(f"获取会话列表失败: {str(e)}")
            return ResultUtil.fail(data=None, msg=f"获取会话列表失败: {str(e)}").model_dump()

    async def get_chat_history_detail(
            self,
            user_id: str,
            chat_id: str,
            page_num: int = 1,
            page_size: int = 20
    ) -> Dict[str, Any]:
        """某个会话的多轮对话（按时间正序，分页；total 为该会话轮次数）"""
        try:
            offset = (page_num - 1) * page_size
            chat_history_list = await self.agent_repository.get_chat_history_detail(
                user_id=user_id,
                chat_id=chat_id,
                offset=offset,
                limit=page_size
            )
            total = await self.agent_repository.get_chat_history_detail_count(user_id, chat_id)

            return ResultUtil.success(data=chat_history_list, total=total).model_dump()
        except Exception as e:
            logger.error(f"获取会话详情失败: {str(e)}")
            return ResultUtil.fail(data=None, msg=f"获取会话详情失败: {str(e)}").model_dump()
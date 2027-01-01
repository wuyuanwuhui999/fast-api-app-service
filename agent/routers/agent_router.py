# agent/routers/agent_router.py
from fastapi import APIRouter, Body, Depends, Query, Header, HTTPException
from fastapi.responses import StreamingResponse
import json
import logging

from common.utils.result_util import ResultEntity, ResultUtil
from agent.services.agent_service import AgentService
from agent.schemas.agent_schema import AgentParamsEntity

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/service/agent", tags=["agent"])


def get_user_id_from_header(x_user_id: str = Header(None, alias="X-User-Id")):
    """从网关传递的header中获取用户ID"""
    if not x_user_id:
        raise HTTPException(status_code=401, detail="未提供用户标识")
    return x_user_id


# ==================== 流式对话接口 ====================

@router.post("/chat")
async def chat(
        chat_params: AgentParamsEntity = Body(..., description="聊天参数（prompt / chatId / modelId）；已移除 showThink / tenantId（流式固定禁用思考、租户固定 music）"),
        current_user_id: str = Depends(get_user_id_from_header),
        agent_service: AgentService = Depends()
):
    """
    Agent 对话（HTTP 流式，唯一对话入口；WebSocket 接口已移除）

    入参：prompt / chatId / modelId（不再接收 showThink / tenantId：流式对话固定禁用思考模式，tenant_id 固定写死为 music）；
    用户身份由网关解析 token 后通过 X-User-Id 透传。
    响应为 text/plain 流式文本（先流式返回工具调用进度，再返回最终回答），最后带 [completed] 结束标记。
    """
    return StreamingResponse(
        agent_service.chat_stream(current_user_id, chat_params),
        media_type="text/plain;charset=utf-8"
    )


@router.get("/getChatSessionList", response_model=ResultEntity)
async def get_chat_session_list(
    pageNum: int = Query(1, ge=1, description="页码"),
    pageSize: int = Query(10, ge=1, le=100, description="每页数量"),
    current_user_id: str = Depends(get_user_id_from_header),
    agent_service: AgentService = Depends()
) -> ResultEntity:
    """会话列表：按 chat_id 分组，每个会话一条（标题 / 最后对话时间 / 轮次数），按最后对话时间倒序分页；total 为会话数。

    只查当前用户 tenant_id='music' 的聊天历史；点某个会话后再调 getChatHistoryDetail 拉该会话的多轮对话。
    """
    result = await agent_service.get_chat_session_list(
        user_id=current_user_id,
        page_num=pageNum,
        page_size=pageSize
    )
    return ResultEntity(**result)


@router.get("/getChatHistoryDetail", response_model=ResultEntity)
async def get_chat_history_detail(
    chatId: str = Query(..., min_length=1, description="会话 id（getChatSessionList 返回的 chatId）"),
    pageNum: int = Query(1, ge=1, description="页码"),
    pageSize: int = Query(20, ge=1, le=100, description="每页轮次数"),
    current_user_id: str = Depends(get_user_id_from_header),
    agent_service: AgentService = Depends()
) -> ResultEntity:
    """会话详情：某个 chatId 下的多轮对话（按时间正序分页，total 为该会话轮次数）。

    只查当前用户 tenant_id='music' 的聊天历史。
    """
    result = await agent_service.get_chat_history_detail(
        user_id=current_user_id,
        chat_id=chatId,
        page_num=pageNum,
        page_size=pageSize
    )
    return ResultEntity(**result)
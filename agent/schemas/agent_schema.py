from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, ConfigDict, Field


class AgentParamsEntity(BaseModel):
    """Agent 流式对话入参（/service/agent/chat）。

    注意（2026-01）：`showThink`、`tenantId` 参数已移除 ——
    - 流式对话固定**禁用思考模式**（不返回 <think> 思考内容）；
    - `tenant_id` 固定写死为 `music`（chat_history 落库 / 会话查询都只认这个租户）。
    老客户端如果还传这两个字段会被 pydantic 忽略（默认忽略多余字段），不影响调用。
    """
    prompt: str = Field(..., description="用户输入的提示词")
    chatId: str = Field(..., description="会话ID")
    modelId: str = Field(..., description="模型ID")


class MusicSchema(BaseModel):
    """音乐数据Schema"""
    id: Optional[int] = None
    song_name: Optional[str] = None
    author_name: Optional[str] = None
    album_name: Optional[str] = None
    cover: Optional[str] = None
    play_url: Optional[str] = None
    label: Optional[str] = None
    is_like: int = Field(default=0, description="是否点赞：0-未点赞，1-已点赞")
    is_favorite: int = Field(default=0, description="是否收藏：0-未收藏，1-已收藏")


class ChatHistorySchema(BaseModel):
    """聊天历史记录Schema"""
    id: Optional[int] = None
    user_id: Optional[str] = None
    tenant_id: Optional[str] = None
    model_id: Optional[str] = None
    files: Optional[str] = None
    chat_id: Optional[str] = None
    prompt: Optional[str] = None
    system_prompt: Optional[str] = None
    think_content: Optional[str] = None
    response_content: Optional[str] = None
    content: Optional[str] = None
    create_time: Optional[datetime] = None

    model_config = ConfigDict(
        from_attributes=True,
        json_encoders={
            datetime: lambda v: v.strftime("%Y-%m-%d %H:%M:%S") if v else None
        }
    )


class ChatModelSchema(BaseModel):
    """模型配置Schema"""
    id: str
    type: str
    api_key: Optional[str] = None
    model_name: str
    base_url: Optional[str] = None
    disabled: int = 0
    create_time: Optional[datetime] = None
    update_time: Optional[datetime] = None

    model_config = ConfigDict(
        from_attributes=True,
        json_encoders={
            datetime: lambda v: v.strftime("%Y-%m-%d %H:%M:%S") if v else None
        }
    )
"""chat_model 模型配置的统一入口（agent / music 智能搜索共用）。"""
import logging
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class ModelConfigRepository:
    """按 modelId 读取 chat_model 表里的模型配置。"""

    def __init__(self, db: Session):
        self.db = db

    def get_model_by_id(self, model_id: str) -> Optional[object]:
        """根据模型ID获取模型配置（disabled = 0 才算可用）"""
        try:
            from chat.models.chat_model import ChatModel
            from chat.schemas.chat_schema import ChatModelSchema

            model = self.db.query(ChatModel).filter(
                ChatModel.id == model_id,
                ChatModel.disabled == 0
            ).first()

            if not model:
                logger.warning(f"[ModelConfig] 模型不存在或已禁用: modelId={model_id}")
                return None

            return ChatModelSchema(
                id=model.id,
                type=model.type,
                api_key=model.api_key,
                model_name=model.model_name,
                base_url=model.base_url,
                disabled=model.disabled,
                create_time=model.create_time,
                update_time=model.update_time,
            )
        except Exception as e:
            logger.error(f"[ModelConfig] 查询模型配置失败: {str(e)}", exc_info=True)
            return None

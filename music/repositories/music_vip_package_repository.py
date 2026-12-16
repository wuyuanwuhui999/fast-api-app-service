"""会员套餐（music_vip_package）仓储：只读列表，供前端会员购买页展示。"""
import json
import logging
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from music.models.music_vip_package import MusicVipPackageModel

logger = logging.getLogger(__name__)


class MusicVipPackageRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_package(self, package_id: int, only_on_sale: bool = True):
        """按 id 取套餐（下单时校验用）；only_on_sale=True 时下架的套餐返回 None。"""
        try:
            q = self.db.query(MusicVipPackageModel).filter(MusicVipPackageModel.id == package_id)
            if only_on_sale:
                q = q.filter(MusicVipPackageModel.status == 1)
            return q.first()
        except Exception as e:
            logger.error(f"查询会员套餐失败: {str(e)}", exc_info=True)
            return None

    def get_vip_package_list(self, status: int = 1) -> List[Dict[str, Any]]:
        """查询套餐列表：默认只返回上架（status=1）的，按 sort 升序、id 升序。

        benefit 在库里是 JSON 数组字符串（如 ["会员专享歌曲","试听无限次"]），
        这里解析成数组返回，方便前端直接渲染；解析失败则原样返回字符串。
        """
        try:
            rows = self.db.query(MusicVipPackageModel).filter(
                MusicVipPackageModel.status == status
            ).order_by(MusicVipPackageModel.sort.asc(), MusicVipPackageModel.id.asc()).all()

            result: List[Dict[str, Any]] = []
            for p in rows:
                benefit: Any = p.benefit
                if benefit:
                    try:
                        parsed = json.loads(benefit)
                        benefit = parsed if isinstance(parsed, list) else benefit
                    except (ValueError, TypeError):
                        pass
                price = getattr(p, "price", None)
                original_price = getattr(p, "original_price", None)
                result.append({
                    "id": getattr(p, "id", None),
                    "name": getattr(p, "name", None),
                    "package_type": getattr(p, "package_type", None),
                    "price": float(price) if price is not None else None,
                    "original_price": float(original_price) if original_price is not None else None,
                    "duration_days": getattr(p, "duration_days", None),
                    "description": getattr(p, "description", None),
                    "benefit": benefit,
                    "is_recommend": getattr(p, "is_recommend", None),
                    "sort": getattr(p, "sort", None),
                    "status": getattr(p, "status", None),
                })
            return result
        except Exception as e:
            logger.error(f"查询会员套餐列表失败: {str(e)}", exc_info=True)
            return []

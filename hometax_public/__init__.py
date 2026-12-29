"""로그인과 제출 기능에 의존하지 않는 국세청 공개 조회."""

from .industries import Industry, industry
from .status import BusinessStatus, business_status

__all__ = ["Industry", "industry", "BusinessStatus", "business_status"]

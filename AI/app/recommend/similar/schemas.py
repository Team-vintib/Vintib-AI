"""유사 상품 조회(item-to-item) 응답 스키마.

상품 메타(제목/썸네일/가격 등)를 채우지 않는다 — AI 쪽에는 상품 메타 소스가 없다(임베딩
테이블에는 `product_id`·카테고리뿐이다). `product_id`+점수만 돌려주고, 화면에 필요한 카드
정보는 그 id로 BE가 채운다. 개인화 추천(`personalize/schemas.py`)도 같은 계약이다.
"""

from pydantic import BaseModel


class SimilarProduct(BaseModel):
    product_id: int
    score: float  # 코사인 유사도(1에 가까울수록 유사)


class SimilarProductsResponse(BaseModel):
    product_id: int
    items: list[SimilarProduct]

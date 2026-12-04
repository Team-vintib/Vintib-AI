import type { HomeRecommendationReasonType } from '@/domains/home/types/homeView.types'

// 추천 섹션 문구 상수 (CH003 "UX 결정" 기준)
export const RECOMMENDATION_ANCHOR_TYPES = ['BID', 'PURCHASE', 'TRYON', 'WISH'] as const

export type RecommendationAnchorType = (typeof RECOMMENDATION_ANCHOR_TYPES)[number]

export const RECOMMENDATION_VERB_PREFIX: Record<RecommendationAnchorType, string> = {
  BID: '입찰한',
  PURCHASE: '구매한',
  TRYON: '시착한',
  WISH: '찜한',
}

export const isRecommendationAnchorType = (
  type: HomeRecommendationReasonType | string,
): type is RecommendationAnchorType =>
  (RECOMMENDATION_ANCHOR_TYPES as readonly string[]).includes(type)

export const RECOMMENDATION_TITLE_ANCHORED = '취향 저격 추천'
export const RECOMMENDATION_TITLE_FALLBACK = '지금 인기 있는 옷'
export const RECOMMENDATION_SUBTITLE_FALLBACK = '찜하거나 시착해 보면 취향에 맞춰 드려요'
export const RECOMMENDATION_EYEBROW = 'Taste pick'
export const RECOMMENDATION_NAME_MAX_LENGTH = 20
export const RECOMMENDATION_VISIBLE_COUNT = 8

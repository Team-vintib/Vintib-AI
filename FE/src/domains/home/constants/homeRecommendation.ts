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

// 추천 라이브 섹션 문구 상수 (CH004 기준)
export const LIVE_RECOMMENDATION_VISIBLE_COUNT = 8
// 콜드스타트(신호·팔로우 없음)에서는 아래 라이브 섹션과 겹치는 양을 줄이려고 4장만 보인다.
export const LIVE_RECOMMENDATION_COLD_START_COUNT = 4
export const LIVE_RECOMMENDATION_TITLE_ANCHORED = '취향에 맞는 라이브'
export const LIVE_RECOMMENDATION_SUBTITLE_ANCHORED = '관심 보인 옷을 바탕으로 골랐어요'
export const LIVE_RECOMMENDATION_TITLE_FOLLOWING = '지금 볼 만한 라이브'
export const LIVE_RECOMMENDATION_SUBTITLE_FOLLOWING = '팔로우한 판매자의 방송을 먼저 모았어요'
export const LIVE_RECOMMENDATION_TITLE_COLD_START = '지금 많이 보는 라이브'
export const LIVE_RECOMMENDATION_SUBTITLE_COLD_START =
  '찜하거나 시착해 보면 취향에 맞는 방송을 골라 드려요'
export const LIVE_RECOMMENDATION_CAPTION_FOLLOWING = '팔로우한 판매자의 방송이에요'
export const LIVE_RECOMMENDATION_CAPTION_LIVE_NOW = '지금 방송 중이에요'
export const LIVE_RECOMMENDATION_CAPTION_UPCOMING = '방송 예정이에요'

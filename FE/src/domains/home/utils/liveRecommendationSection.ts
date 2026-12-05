import {
  isRecommendationAnchorType,
  LIVE_RECOMMENDATION_CAPTION_FOLLOWING,
  LIVE_RECOMMENDATION_CAPTION_LIVE_NOW,
  LIVE_RECOMMENDATION_CAPTION_UPCOMING,
  LIVE_RECOMMENDATION_COLD_START_COUNT,
  LIVE_RECOMMENDATION_SUBTITLE_ANCHORED,
  LIVE_RECOMMENDATION_SUBTITLE_COLD_START,
  LIVE_RECOMMENDATION_SUBTITLE_FOLLOWING,
  LIVE_RECOMMENDATION_TITLE_ANCHORED,
  LIVE_RECOMMENDATION_TITLE_COLD_START,
  LIVE_RECOMMENDATION_TITLE_FOLLOWING,
  LIVE_RECOMMENDATION_VISIBLE_COUNT,
  RECOMMENDATION_VERB_PREFIX,
} from '@/domains/home/constants/homeRecommendation'
import type { HomeRecommendedLiveItem } from '@/domains/home/types/homeView.types'
import {
  getSubjectParticle,
  getWithParticle,
  truncateRecommendationName,
} from '@/domains/home/utils/recommendationText'

export interface LiveRecommendationSection {
  title: string
  subtitle: string
  items: HomeRecommendedLiveItem[]
  captions: Map<number, string>
}

const hasViewers = (item: HomeRecommendedLiveItem) =>
  item.status === 'LIVE' && (item.viewerCount ?? 0) >= 1

// CH004 문구 표 기준. 모르는 type이면 문구를 붙이지 않는다(undefined).
export const toLiveRecommendationCaption = (item: HomeRecommendedLiveItem): string | undefined => {
  if (isRecommendationAnchorType(item.reasonType)) {
    const verb = RECOMMENDATION_VERB_PREFIX[item.reasonType]
    // EXACT가 아니면(null·모르는 값 포함) 약한 쪽 주장인 SIMILAR 문구를 쓴다.
    const isExact = item.matchType === 'EXACT'
    const trimmedName = item.anchorProductName?.trim() ?? ''

    if (!trimmedName) {
      return isExact ? `${verb} 상품이 나오는 방송이에요` : `${verb} 상품과 비슷한 상품이 나와요`
    }

    const { text, lastChar } = truncateRecommendationName(trimmedName)

    return isExact
      ? `${verb} '${text}'${getSubjectParticle(lastChar)} 나오는 방송이에요`
      : `${verb} '${text}'${getWithParticle(lastChar)} 비슷한 상품이 나와요`
  }

  switch (item.reasonType) {
    case 'FOLLOWING':
      return LIVE_RECOMMENDATION_CAPTION_FOLLOWING
    case 'LIVE_NOW':
      return hasViewers(item)
        ? `지금 ${(item.viewerCount ?? 0).toLocaleString('ko-KR')}명이 보고 있어요`
        : LIVE_RECOMMENDATION_CAPTION_LIVE_NOW
    case 'UPCOMING':
      return LIVE_RECOMMENDATION_CAPTION_UPCOMING
    default:
      return undefined
  }
}

const isColdStartType = (type: string) => type === 'LIVE_NOW' || type === 'UPCOMING'

// 추천 라이브 섹션의 제목·부제·보일 카드·카드별 문구를 만든다. 보일 것이 없으면 null(섹션 숨김).
export const toLiveRecommendationSection = (
  recommendedLives: HomeRecommendedLiveItem[],
): LiveRecommendationSection | null => {
  const visible = recommendedLives.slice(0, LIVE_RECOMMENDATION_VISIBLE_COUNT)

  if (visible.length === 0) {
    return null
  }

  const hasAnchor = visible.some((item) => isRecommendationAnchorType(item.reasonType))
  const isColdStart = visible.every((item) => isColdStartType(item.reasonType))
  let title = LIVE_RECOMMENDATION_TITLE_FOLLOWING
  let subtitle = LIVE_RECOMMENDATION_SUBTITLE_FOLLOWING
  let items = visible

  if (hasAnchor) {
    title = LIVE_RECOMMENDATION_TITLE_ANCHORED
    subtitle = LIVE_RECOMMENDATION_SUBTITLE_ANCHORED
  } else if (isColdStart) {
    // 신호도 팔로우도 없는 회원: 시청자가 있는 방송이 하나도 없으면 아래 라이브 섹션과 같은 목록이라 숨긴다.
    if (!visible.some(hasViewers)) {
      return null
    }

    title = LIVE_RECOMMENDATION_TITLE_COLD_START
    subtitle = LIVE_RECOMMENDATION_SUBTITLE_COLD_START
    items = visible.slice(0, LIVE_RECOMMENDATION_COLD_START_COUNT)
  }

  const captions = new Map<number, string>()

  items.forEach((item) => {
    const caption = toLiveRecommendationCaption(item)

    if (caption) {
      captions.set(item.id, caption)
    }
  })

  return { title, subtitle, items, captions }
}

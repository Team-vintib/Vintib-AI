import {
  isRecommendationAnchorType,
  RECOMMENDATION_NAME_MAX_LENGTH,
  RECOMMENDATION_SUBTITLE_FALLBACK,
  RECOMMENDATION_TITLE_ANCHORED,
  RECOMMENDATION_TITLE_FALLBACK,
  RECOMMENDATION_VERB_PREFIX,
  RECOMMENDATION_VISIBLE_COUNT,
} from '@/domains/home/constants/homeRecommendation'
import type { RecommendationAnchorType } from '@/domains/home/constants/homeRecommendation'
import type { HomeRecommendedProductItem } from '@/domains/home/types/homeView.types'

interface RecommendationGroup {
  type: RecommendationAnchorType
  count: number
  name: string | null
}

const truncateName = (rawName: string) => {
  const chars = Array.from(rawName.trim())

  if (chars.length > RECOMMENDATION_NAME_MAX_LENGTH) {
    // 자른 자리가 공백이면 "니트 …"처럼 보이지 않게 끝 공백을 지운 뒤 말줄임표를 붙인다.
    const kept = Array.from(chars.slice(0, RECOMMENDATION_NAME_MAX_LENGTH).join('').trimEnd())
    return { text: `${kept.join('')}…`, lastChar: kept[kept.length - 1] ?? '' }
  }

  return { text: chars.join(''), lastChar: chars[chars.length - 1] ?? '' }
}

// 한글 음절이고 받침이 있으면 '과', 그 외(받침 없음·한글 아님)는 '와'
const getParticle = (lastChar: string) => {
  const code = lastChar.codePointAt(0) ?? 0

  return code >= 0xac00 && code <= 0xd7a3 && (code - 0xac00) % 28 !== 0 ? '과' : '와'
}

// CH003 "UX 결정" 기준: 대표 근거(최다 묶음, 동률이면 먼저 나온 묶음)로 제목·부제를 만들고 다른 묶음 카드에만 caption을 붙인다.
export const toRecommendationHeader = (
  items: HomeRecommendedProductItem[],
): { title: string; subtitle: string; captions: Map<number, string> } => {
  const visibleItems = items.slice(0, RECOMMENDATION_VISIBLE_COUNT)
  const groups = new Map<string, RecommendationGroup>()

  visibleItems.forEach((item) => {
    if (!isRecommendationAnchorType(item.reasonType)) {
      return
    }

    const key = `${item.reasonType}:${item.anchorProductId ?? 'none'}`
    const group = groups.get(key)

    if (group) {
      group.count += 1
    } else {
      groups.set(key, { type: item.reasonType, count: 1, name: item.anchorProductName })
    }
  })

  let topKey: string | null = null
  let topGroup: RecommendationGroup | null = null

  groups.forEach((group, key) => {
    if (!topGroup || group.count > topGroup.count) {
      topKey = key
      topGroup = group
    }
  })

  if (!topGroup || topKey === null) {
    return {
      title: RECOMMENDATION_TITLE_FALLBACK,
      subtitle: RECOMMENDATION_SUBTITLE_FALLBACK,
      captions: new Map(),
    }
  }

  const { type, name } = topGroup as RecommendationGroup
  const verb = RECOMMENDATION_VERB_PREFIX[type]
  const trimmedName = name?.trim() ?? ''
  let subtitle = `${verb} 상품과 닮은 옷`

  if (trimmedName) {
    const truncated = truncateName(trimmedName)
    subtitle = `${verb} '${truncated.text}'${getParticle(truncated.lastChar)} 닮은 옷`
  }

  const captions = new Map<number, string>()

  visibleItems.forEach((item) => {
    if (
      isRecommendationAnchorType(item.reasonType) &&
      `${item.reasonType}:${item.anchorProductId ?? 'none'}` !== topKey
    ) {
      captions.set(item.id, `${RECOMMENDATION_VERB_PREFIX[item.reasonType]} 상품과 비슷해요`)
    }
  })

  return { title: RECOMMENDATION_TITLE_ANCHORED, subtitle, captions }
}

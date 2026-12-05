import { RECOMMENDATION_NAME_MAX_LENGTH } from '@/domains/home/constants/homeRecommendation'

// 추천 근거 문구에 넣는 상품명: 20자에서 자르고 말줄임표를 붙인다(상품 추천·라이브 추천 공용).
export const truncateRecommendationName = (rawName: string) => {
  const chars = Array.from(rawName.trim())

  if (chars.length > RECOMMENDATION_NAME_MAX_LENGTH) {
    // 자른 자리가 공백이면 "니트 …"처럼 보이지 않게 끝 공백을 지운 뒤 말줄임표를 붙인다.
    const kept = Array.from(chars.slice(0, RECOMMENDATION_NAME_MAX_LENGTH).join('').trimEnd())
    return { text: `${kept.join('')}…`, lastChar: kept[kept.length - 1] ?? '' }
  }

  return { text: chars.join(''), lastChar: chars[chars.length - 1] ?? '' }
}

// 한글 음절이고 받침이 있는지. 받침 없음·한글 아님은 false다.
const hasFinalConsonant = (lastChar: string) => {
  const code = lastChar.codePointAt(0) ?? 0

  return code >= 0xac00 && code <= 0xd7a3 && (code - 0xac00) % 28 !== 0
}

// '과'/'와'
export const getWithParticle = (lastChar: string) => (hasFinalConsonant(lastChar) ? '과' : '와')

// '이'/'가'
export const getSubjectParticle = (lastChar: string) => (hasFinalConsonant(lastChar) ? '이' : '가')

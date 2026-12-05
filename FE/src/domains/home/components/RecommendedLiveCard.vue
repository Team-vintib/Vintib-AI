<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'

import fallbackImageUrl from '@/assets/images/products/product-denim-jacket.webp'
import { isRecommendationAnchorType } from '@/domains/home/constants/homeRecommendation'
import type { HomeRecommendedLiveItem } from '@/domains/home/types/homeView.types'
import type { RouteLocationRaw } from 'vue-router'

// 추천 라이브 선반 전용 카드(CH004 결정 7). 기존 LiveCard와 모양이 달라 따로 둔다.
const props = withDefaults(
  defineProps<{
    live: HomeRecommendedLiveItem
    caption?: string
    to?: RouteLocationRaw
  }>(),
  {
    caption: undefined,
    to: undefined,
  },
)

// 근거 유형 아이콘(24x24 stroke path). 모르는 type은 아이콘 없이 문구만 보인다.
const REASON_ICON_PATHS: Record<string, string> = {
  WISH: 'M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z',
  TRYON: 'M8 4L3 7l2 4 2-1v10h10V10l2 1 2-4-5-3a3 3 0 0 1-6 0z',
  BID: 'M12 19V5M6 11l6-6 6 6',
  PURCHASE: 'M6 8h12l-1 12H7L6 8zM9 8a3 3 0 0 1 6 0',
  FOLLOWING: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 20a8 8 0 0 1 16 0',
  LIVE_NOW: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  UPCOMING: 'M5 6h14v14H5zM5 10h14M9 3v4M15 3v4',
}

const rootComponent = computed(() => (props.to ? RouterLink : 'article'))
const rootProps = computed(() => (props.to ? { to: props.to } : {}))
const isScheduled = computed(() => props.live.status === 'SCHEDULED')
const displayImageUrl = computed(() => props.live.thumbnailUrl || fallbackImageUrl)
const reasonIconPath = computed(() => REASON_ICON_PATHS[props.live.reasonType])
// 개인화 근거(찜·시착·입찰·구매)만 강조색 아이콘으로 구분한다.
const isAnchorReason = computed(() => isRecommendationAnchorType(props.live.reasonType))

const handleImageError = (event: Event) => {
  if (event.target instanceof HTMLImageElement) {
    event.target.onerror = null
    event.target.src = fallbackImageUrl
  }
}

const formatSchedule = (value?: string) => {
  if (!value) {
    return '일정 확인'
  }

  return new Intl.DateTimeFormat('ko-KR', {
    month: 'long',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  }).format(new Date(value))
}
</script>

<template>
  <component :is="rootComponent" class="rec-live-card" v-bind="rootProps">
    <span class="rec-live-card__media">
      <img
        class="rec-live-card__image"
        :src="displayImageUrl"
        :alt="live.title"
        @error="handleImageError"
      />
      <span v-if="isScheduled" class="rec-live-card__pill rec-live-card__pill--start">
        {{ formatSchedule(live.scheduledAt) }}
      </span>
      <template v-else>
        <span class="rec-live-card__pill rec-live-card__pill--start rec-live-card__pill--live">
          LIVE
        </span>
        <span
          v-if="live.viewerCount !== undefined"
          class="rec-live-card__pill rec-live-card__pill--end"
        >
          {{ live.viewerCount.toLocaleString('ko-KR') }}명
        </span>
      </template>
      <span v-if="caption" class="rec-live-card__reason">
        <svg
          v-if="reasonIconPath"
          class="rec-live-card__reason-icon"
          :class="{ 'rec-live-card__reason-icon--anchor': isAnchorReason }"
          viewBox="0 0 24 24"
          aria-hidden="true"
        >
          <path :d="reasonIconPath" />
        </svg>
        <span class="rec-live-card__reason-text">{{ caption }}</span>
      </span>
    </span>
    <span class="rec-live-card__body">
      <strong class="rec-live-card__title">{{ live.title }}</strong>
      <span class="rec-live-card__meta">
        <template v-if="isScheduled">
          {{ live.hostName }} · 예정 상품 {{ live.scheduledProductCount ?? 0 }}개
        </template>
        <template v-else>{{ live.hostName }}</template>
      </span>
    </span>
  </component>
</template>

<style scoped lang="scss">
// 추천 선반만 쓰는 모양 값(CH004 결정 7). 홈의 다른 카드는 5px 토큰을 그대로 쓴다.
.rec-live-card {
  --rec-live-radius: 20px;
  --rec-live-pill-height: 26px;
  --rec-live-glass: rgba(20, 19, 18, 0.58);
  --rec-live-glass-light: rgba(10, 10, 10, 0.5);

  display: grid;
  align-content: start;
  gap: 14px;
  min-width: 0;
  color: inherit;
}

.rec-live-card__media {
  position: relative;
  overflow: hidden;
  display: block;
  aspect-ratio: 16 / 11;
  border-radius: var(--rec-live-radius);
  background: var(--color-image-frame);
}

.rec-live-card__image {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  filter: saturate(0.9) brightness(0.92);
  transition: transform var(--transition-emphasized);
}

.rec-live-card:hover .rec-live-card__image {
  transform: scale(1.035);
}

.rec-live-card:focus-visible {
  border-radius: var(--rec-live-radius);
  outline: 2px solid var(--color-primary);
  outline-offset: 3px;
}

.rec-live-card__pill {
  position: absolute;
  top: var(--space-3);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: var(--rec-live-pill-height);
  padding: 0 10px;
  border-radius: calc(var(--rec-live-pill-height) / 2);
  background: var(--rec-live-glass-light);
  color: var(--color-text-primary);
  font-size: var(--font-size-xs);
  font-weight: var(--font-weight-medium);
  font-variant-numeric: tabular-nums;
  line-height: var(--line-height-xs);
  backdrop-filter: blur(18px) saturate(1.6);
}

.rec-live-card__pill--start {
  left: var(--space-3);
}

.rec-live-card__pill--end {
  right: var(--space-3);
}

.rec-live-card__pill--live {
  background: var(--color-live);
  color: var(--color-primary-strong);
  font-size: var(--font-size-2xs);
  font-weight: var(--font-weight-semibold);
  letter-spacing: 0.06em;
  backdrop-filter: none;
}

.rec-live-card__pill--live::before {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  content: '';
  animation: rec-live-pulse var(--duration-pulse) ease-in-out infinite;
}

@keyframes rec-live-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }

  50% {
    opacity: 0.35;
    transform: scale(0.7);
  }
}

// 미디어 아래쪽 유리 띠: 근거 아이콘 + 문구(최대 두 줄)
.rec-live-card__reason {
  position: absolute;
  right: 10px;
  bottom: 10px;
  left: 10px;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 9px 14px 9px var(--space-3);
  border-radius: 14px;
  background: var(--rec-live-glass);
  box-shadow: inset 0 0 0 1px var(--overlay-hairline);
  backdrop-filter: blur(24px) saturate(1.8);
}

.rec-live-card__reason-icon {
  flex: none;
  width: var(--space-4);
  height: var(--space-4);
  fill: none;
  stroke: var(--color-text-secondary);
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 2;
}

.rec-live-card__reason-icon--anchor {
  stroke: var(--color-text-primary);
}

.rec-live-card__reason-text {
  display: -webkit-box;
  overflow: hidden;
  min-width: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-medium);
  letter-spacing: -0.01em;
  line-height: var(--line-height-snug);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.rec-live-card__body {
  display: grid;
  gap: var(--space-1);
  padding: 0 var(--space-1);
}

.rec-live-card__title {
  display: -webkit-box;
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-md);
  font-weight: var(--font-weight-semibold);
  letter-spacing: -0.02em;
  line-height: var(--line-height-relaxed);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.rec-live-card__meta {
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  line-height: var(--line-height-snug);
}

@media (prefers-reduced-motion: reduce) {
  .rec-live-card__image {
    transition: none;
  }

  .rec-live-card:hover .rec-live-card__image {
    transform: none;
  }

  .rec-live-card__pill--live::before {
    animation: none;
  }
}
</style>

<script setup lang="ts">
import { computed, ref } from 'vue'

import RecommendedLiveCard from '@/domains/home/components/RecommendedLiveCard.vue'
import { LIVE_RECOMMENDATION_TITLE_ANCHORED } from '@/domains/home/constants/homeRecommendation'
import { useHorizontalShelf } from '@/domains/home/composables/useHorizontalShelf'
import { toLiveRecommendationSection } from '@/domains/home/utils/liveRecommendationSection'
import type {
  HomeRecommendationStatus,
  HomeRecommendedLiveItem,
} from '@/domains/home/types/homeView.types'

// 회원 홈 추천 라이브 섹션(CH004). 불러오는 중이면 스켈레톤, 보일 것이 없으면 아무것도 그리지 않는다.
const props = defineProps<{
  recommendedLives: HomeRecommendedLiveItem[]
  status: HomeRecommendationStatus
}>()

const section = computed(() =>
  props.status === 'ready' ? toLiveRecommendationSection(props.recommendedLives) : null,
)
const visibleLives = computed(() => section.value?.items ?? [])
const shelfRef = ref<HTMLElement | null>(null)
const { canScrollPrev, canScrollNext, scrollByPage, handleKeydown } = useHorizontalShelf(
  shelfRef,
  visibleLives,
)

// 진행 중 방송만 시청 화면으로 간다. 예정 방송은 기존 예약 라이브 섹션처럼 링크가 없다.
const getLivePath = (live: HomeRecommendedLiveItem) =>
  live.status === 'LIVE' ? `/lives/${live.id}` : undefined
</script>

<template>
  <section
    v-if="status === 'loading'"
    class="live-recommendation"
    aria-labelledby="recommended-live-title-skeleton"
    aria-busy="true"
  >
    <div class="live-recommendation__header">
      <div class="live-recommendation__heading">
        <h2 id="recommended-live-title-skeleton" class="live-recommendation__title">
          {{ LIVE_RECOMMENDATION_TITLE_ANCHORED }}
        </h2>
        <p class="live-recommendation__subtitle">추천 라이브를 불러오는 중입니다.</p>
      </div>
    </div>
    <ul class="live-recommendation__list live-recommendation__list--skeleton" aria-hidden="true">
      <li v-for="index in 4" :key="index" class="live-recommendation__skeleton">
        <span class="live-recommendation__skeleton-media" />
        <span class="live-recommendation__skeleton-line" />
        <span
          class="live-recommendation__skeleton-line live-recommendation__skeleton-line--short"
        />
      </li>
    </ul>
  </section>

  <section v-else-if="section" class="live-recommendation" aria-labelledby="recommended-live-title">
    <div class="live-recommendation__header">
      <div class="live-recommendation__heading">
        <h2 id="recommended-live-title" class="live-recommendation__title">{{ section.title }}</h2>
        <p class="live-recommendation__subtitle">{{ section.subtitle }}</p>
      </div>
      <div class="live-recommendation__actions">
        <button
          class="live-recommendation__nav"
          type="button"
          aria-label="이전 추천 라이브"
          aria-controls="recommended-live-shelf"
          :disabled="!canScrollPrev"
          @click="scrollByPage(-1)"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7" /></svg>
        </button>
        <button
          class="live-recommendation__nav"
          type="button"
          aria-label="다음 추천 라이브"
          aria-controls="recommended-live-shelf"
          :disabled="!canScrollNext"
          @click="scrollByPage(1)"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7" /></svg>
        </button>
      </div>
    </div>
    <div
      id="recommended-live-shelf"
      ref="shelfRef"
      class="live-recommendation__shelf"
      tabindex="0"
      role="region"
      :aria-label="`${section.title} 목록`"
      @keydown="handleKeydown"
    >
      <ul class="live-recommendation__list">
        <li v-for="live in visibleLives" :key="live.id">
          <RecommendedLiveCard
            :live="live"
            :caption="section.captions.get(live.id)"
            :to="getLivePath(live)"
          />
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped lang="scss">
// 추천 선반만 쓰는 모양 값(CH004 결정 7): 큰 제목, 원형 이동 버튼, 한 줄에 3장과 조금.
.live-recommendation {
  --live-rec-radius: 20px;
  --live-rec-nav-size: 44px;
  --live-rec-nav-fill: rgba(242, 240, 237, 0.08);
  --live-rec-nav-fill-hover: rgba(242, 240, 237, 0.16);

  display: grid;
  width: 100%;
  min-width: 0;
  gap: 22px;
}

.live-recommendation__header {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-4);
}

.live-recommendation__heading {
  display: grid;
  min-width: 0;
  gap: var(--space-2);
}

.live-recommendation__title {
  color: var(--color-text-primary);
  font-family: var(--font-display);
  font-size: var(--font-size-3xl-plus);
  font-weight: var(--font-weight-semibold);
  letter-spacing: -0.035em;
  line-height: 1.1;
}

.live-recommendation__subtitle {
  color: var(--color-text-muted);
  font-size: var(--font-size-body);
  line-height: var(--line-height-relaxed);
}

.live-recommendation__actions {
  display: flex;
  gap: var(--space-2);
}

.live-recommendation__nav {
  display: grid;
  place-items: center;
  width: var(--live-rec-nav-size);
  height: var(--live-rec-nav-size);
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: var(--live-rec-nav-fill);
  color: var(--color-text-primary);
  transition: background-color var(--transition-base);
}

.live-recommendation__nav svg {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 2.2;
}

.live-recommendation__nav:hover:not(:disabled) {
  background: var(--live-rec-nav-fill-hover);
}

.live-recommendation__nav:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.live-recommendation__nav:disabled {
  color: var(--color-text-disabled);
  cursor: default;
}

.live-recommendation__shelf {
  overflow-x: auto;
  // 카드 focus 윤곽선이 잘리지 않게 안쪽 여백을 두고 같은 만큼 바깥으로 당긴다.
  margin: calc(-1 * var(--space-2));
  padding: var(--space-2);
  overscroll-behavior-x: contain;
  scroll-behavior: smooth;
  scroll-padding-inline: var(--space-2);
  scroll-snap-type: x mandatory;
  scrollbar-width: none;
}

.live-recommendation__shelf:focus-visible {
  border-radius: var(--live-rec-radius);
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.live-recommendation__list {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: calc((100% - 3 * var(--space-5)) / 3.25);
  gap: var(--space-5);
  margin: 0;
  padding: 0;
  list-style: none;
}

.live-recommendation__list > li {
  min-width: 0;
  scroll-snap-align: start;
}

.live-recommendation__list--skeleton {
  overflow: hidden;
}

.live-recommendation__skeleton {
  display: grid;
  gap: var(--space-3);
  animation: live-recommendation-pulse 1.4s ease-in-out infinite;
}

.live-recommendation__skeleton-media {
  display: block;
  aspect-ratio: 16 / 11;
  border-radius: var(--live-rec-radius);
  background: var(--color-surface);
}

.live-recommendation__skeleton-line {
  display: block;
  width: 80%;
  height: 14px;
  border-radius: 7px;
  background: var(--color-surface);
}

.live-recommendation__skeleton-line--short {
  width: 40%;
}

@keyframes live-recommendation-pulse {
  0%,
  100% {
    opacity: 1;
  }

  50% {
    opacity: 0.55;
  }
}

@media (max-width: 768px) {
  .live-recommendation__title {
    font-size: var(--font-size-2xl);
  }

  .live-recommendation__list {
    grid-auto-columns: calc((100% - var(--space-5)) / 1.8);
  }
}

@media (max-width: 520px) {
  .live-recommendation__actions {
    display: none;
  }

  .live-recommendation__list {
    grid-auto-columns: calc(100% / 1.15);
    gap: var(--space-3);
  }
}

@media (prefers-reduced-motion: reduce) {
  .live-recommendation__shelf {
    scroll-behavior: auto;
  }

  .live-recommendation__skeleton {
    animation: none;
  }
}
</style>

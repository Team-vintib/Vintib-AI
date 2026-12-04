<script setup lang="ts">
import HomeSection from '@/domains/home/components/HomeSection.vue'
import {
  RECOMMENDATION_EYEBROW,
  RECOMMENDATION_TITLE_ANCHORED,
} from '@/domains/home/constants/homeRecommendation'
</script>

<template>
  <div class="recommendation-skeleton" aria-busy="true">
    <HomeSection
      title-id="recommended-product-title-skeleton"
      :eyebrow="RECOMMENDATION_EYEBROW"
      :title="RECOMMENDATION_TITLE_ANCHORED"
    >
      <span class="sr-only">추천 상품을 불러오는 중입니다.</span>
      <ul class="recommendation-skeleton__list" aria-hidden="true">
        <li v-for="index in 4" :key="index" class="recommendation-skeleton__card">
          <span class="recommendation-skeleton__image" />
          <span class="recommendation-skeleton__line recommendation-skeleton__line--short" />
          <span class="recommendation-skeleton__line" />
          <span class="recommendation-skeleton__line recommendation-skeleton__line--price" />
        </li>
      </ul>
    </HomeSection>
  </div>
</template>

<style scoped lang="scss">
.sr-only {
  position: absolute;
  overflow: hidden;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.recommendation-skeleton__list {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: calc((100% - 4 * var(--space-5)) / 4.3);
  gap: var(--space-5);
  margin: 0;
  padding: 0;
  overflow: hidden;
  list-style: none;
}

.recommendation-skeleton__card {
  display: grid;
  min-width: 0;
  gap: var(--space-2);
  animation: recommendation-skeleton-pulse 1.4s ease-in-out infinite;
}

.recommendation-skeleton__image {
  display: block;
  aspect-ratio: 4 / 5;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-media);
  background: var(--color-image-frame);
}

.recommendation-skeleton__line {
  display: block;
  width: 85%;
  height: 14px;
  border-radius: var(--radius-card);
  background: var(--color-surface);
}

.recommendation-skeleton__line--short {
  width: 45%;
}

.recommendation-skeleton__line--price {
  width: 60%;
  height: 18px;
}

@keyframes recommendation-skeleton-pulse {
  0%,
  100% {
    opacity: 1;
  }

  50% {
    opacity: 0.55;
  }
}

@media (max-width: 768px) {
  .recommendation-skeleton__list {
    grid-auto-columns: calc((100% - var(--space-5)) / 2.3);
  }
}

@media (max-width: 520px) {
  .recommendation-skeleton__list {
    grid-auto-columns: calc(100% / 1.2);
    gap: var(--space-3);
  }
}

@media (prefers-reduced-motion: reduce) {
  .recommendation-skeleton__card {
    animation: none;
  }
}
</style>

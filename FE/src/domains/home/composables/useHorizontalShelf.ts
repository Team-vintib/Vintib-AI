import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { Ref, WatchSource } from 'vue'

// 가로 스크롤 선반: 끝 도달 여부, 버튼/키보드 이동을 제공한다.
export const useHorizontalShelf = (
  shelfRef: Ref<HTMLElement | null>,
  dataSource: WatchSource,
) => {
  const canScrollPrev = ref(false)
  const canScrollNext = ref(false)
  let resizeObserver: ResizeObserver | null = null

  const update = () => {
    const el = shelfRef.value

    if (!el) {
      canScrollPrev.value = false
      canScrollNext.value = false
      return
    }

    canScrollPrev.value = el.scrollLeft > 1
    canScrollNext.value = el.scrollLeft + el.clientWidth < el.scrollWidth - 1
  }

  const getScrollBehavior = (): ScrollBehavior =>
    window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'

  const getStep = () => {
    const el = shelfRef.value
    const firstItem = el?.querySelector('li')

    if (!el || !(firstItem instanceof HTMLElement)) {
      return 0
    }

    const gap = parseFloat(getComputedStyle(el.firstElementChild ?? el).columnGap) || 0

    return firstItem.offsetWidth + gap
  }

  const scrollByPage = (direction: -1 | 1) => {
    const el = shelfRef.value
    const step = getStep()

    if (!el || step === 0) {
      return
    }

    const visibleCards = Math.max(1, Math.floor(el.clientWidth / step))

    el.scrollBy({ left: direction * step * visibleCards, behavior: getScrollBehavior() })
  }

  const handleKeydown = (event: KeyboardEvent) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') {
      return
    }

    const el = shelfRef.value
    const step = getStep()

    if (!el || step === 0) {
      return
    }

    event.preventDefault()
    el.scrollBy({
      left: (event.key === 'ArrowLeft' ? -1 : 1) * step,
      behavior: getScrollBehavior(),
    })
  }

  // 선반은 v-if 안에 있어 나중에 생길 수 있으므로 ref가 바뀔 때마다 리스너를 옮겨 단다.
  watch(
    shelfRef,
    (el, previous) => {
      previous?.removeEventListener('scroll', update)
      resizeObserver?.disconnect()
      resizeObserver = null

      if (el) {
        el.addEventListener('scroll', update, { passive: true })

        if (typeof ResizeObserver !== 'undefined') {
          resizeObserver = new ResizeObserver(update)
          resizeObserver.observe(el)
        }
      }

      void nextTick(update)
    },
    { flush: 'post' },
  )

  onMounted(() => {
    void nextTick(update)
  })

  onBeforeUnmount(() => {
    shelfRef.value?.removeEventListener('scroll', update)
    resizeObserver?.disconnect()
    resizeObserver = null
  })

  watch(dataSource, () => {
    void nextTick(update)
  })

  return { canScrollPrev, canScrollNext, scrollByPage, handleKeydown }
}

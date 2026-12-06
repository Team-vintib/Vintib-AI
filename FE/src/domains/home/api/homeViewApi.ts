import {
  homeMockData,
  homeMockRecommendedLivesMixed,
  homeMockRecommendedProductsMixed,
} from '@/domains/home/constants/homeMockData'
import {
  LIVE_RECOMMENDATION_VISIBLE_COUNT,
  RECOMMENDATION_VISIBLE_COUNT,
} from '@/domains/home/constants/homeRecommendation'
import type {
  HomeCategoryProductSection,
  HomeFollowedSellerItem,
  HomeLiveCardItem,
  HomeProductCardItem,
  HomeProductSaleStatus,
  HomeRecommendedLiveItem,
  HomeRecommendedProductItem,
  HomeViewData,
} from '@/domains/home/types/homeView.types'
import { http } from '@/shared/api/http'
import type { ApiResponse } from '@/shared/types/api.types'

// VITE_HOME_API_ENABLED=false 일 때만 mock 데이터를 사용합니다(기본값은 실 API).
const HOME_API_ENABLED = import.meta.env.VITE_HOME_API_ENABLED !== 'false'

type HomeLiveBroadcastStatus = 'LIVE' | 'SCHEDULED'
type HomeProductSellType = 'NORMAL' | 'AUCTION_SCHEDULED'
type HomeProductSellStatus = 'ON_SALE' | 'RESERVED' | 'SOLD_OUT'

interface HomeLiveCardResponse {
  liveId: number
  title: string
  hostId: number
  hostNickname: string
  thumbnailUrl: string
  broadcastStatus: HomeLiveBroadcastStatus
  scheduledAt: string | null
  startedAt?: string | null
  viewerCount: number | null
  productCount: number | null
  reservationCount?: number | null
  categoryName?: string | null
}

interface HomeProductCardResponse {
  productId: number
  name: string
  brand: string
  thumbnailUrl: string
  sellType: HomeProductSellType
  sellStatus: HomeProductSellStatus
  price: number | null
  auctionScheduled: boolean
  sellerName?: string | null
  categoryName?: string | null
  isWished?: boolean | null
  startingBid?: number | null
  auctionStartsAt?: string | null
}

interface HomeCategoryProductSectionResponse {
  id: string
  title: string
  categoryName: string
  products: HomeProductCardResponse[]
}

interface HomeContentResponse {
  liveNow: HomeLiveCardResponse[]
  scheduledLives: HomeLiveCardResponse[]
  onSaleProducts: HomeProductCardResponse[]
  upcomingAuctionProducts: HomeProductCardResponse[]
  categoryProductSections?: HomeCategoryProductSectionResponse[]
}

interface HomeFollowedSellerResponse {
  sellerId: number
  sellerName: string
  profileImageUrl: string
  coverImageUrl: string
  followerCount: number
  followingCount?: number | null
  productCount: number
  liveCount?: number | null
  liveId: number | null
  liveStatus: HomeLiveBroadcastStatus | null
  liveTitle: string | null
  liveAt: string | null
}

interface FollowingContentResponse {
  empty: boolean
  lives: HomeLiveCardResponse[]
  products: HomeProductCardResponse[]
  followedSellers?: HomeFollowedSellerResponse[]
}

// BE `RecommendationReasonResponse` 기준 (REC-001)
interface RecommendationReasonResponse {
  type: string
  anchorProductId: number | null
  anchorProductName: string | null
}

// BE `HomeRecommendationItemResponse` 기준 (REC-001)
interface HomeRecommendationItemResponse {
  product: HomeProductCardResponse
  reason: RecommendationReasonResponse
}

// BE `HomeRecommendationResponse` 기준 (REC-001)
interface HomeRecommendationResponse {
  items: HomeRecommendationItemResponse[]
}

// BE `LiveRecommendationReasonResponse` 기준 (REC-001, CH005)
// matchedProductId·matchedProductName도 내려오지만 화면에 쓰지 않아 받지 않는다.
interface LiveRecommendationReasonResponse {
  type: string
  matchType: string | null
  anchorProductId: number | null
  anchorProductName: string | null
}

// BE `HomeLiveRecommendationItemResponse` 기준 (REC-001, CH005)
interface HomeLiveRecommendationItemResponse {
  live: HomeLiveCardResponse
  reason: LiveRecommendationReasonResponse
}

// BE `HomeLiveRecommendationResponse` 기준 (REC-001, CH005)
interface HomeLiveRecommendationResponse {
  items: HomeLiveRecommendationItemResponse[]
}

interface GetHomeViewDataOptions {
  isAuthenticated?: boolean
}

const FALLBACK_SELLER_NAME = '판매자 정보 확인 중'
const CATEGORY_SECTION_PRODUCT_LIMIT = 8
const MIDDLE_CATEGORY_ORDER = [
  '아우터',
  '상의',
  '하의',
  '원피스',
  '신발',
  '가방',
  '액세서리',
] as const
const MIDDLE_CATEGORY_NAMES = new Set<string>(MIDDLE_CATEGORY_ORDER)
const SMALL_CATEGORY_TO_MIDDLE_CATEGORY: Record<string, (typeof MIDDLE_CATEGORY_ORDER)[number]> = {
  자켓: '아우터',
  코트: '아우터',
  가디건: '아우터',
  패딩: '아우터',
  후드집업: '아우터',
  티셔츠: '상의',
  셔츠: '상의',
  니트: '상의',
  후드티: '상의',
  맨투맨: '상의',
  민소매: '상의',
  데님: '하의',
  슬랙스: '하의',
  카고팬츠: '하의',
  스커트: '하의',
  숏팬츠: '하의',
  '트레이닝/조거': '하의',
  코튼팬츠: '하의',
  원피스: '원피스',
  '원피스 및 점프슈트': '원피스',
  점프슈트: '원피스',
  스니커즈: '신발',
  부츠: '신발',
  구두: '신발',
  '샌들/슬리퍼': '신발',
  백팩: '가방',
  숄더백: '가방',
  토트백: '가방',
  크로스백: '가방',
  파우치: '가방',
  모자: '액세서리',
  벨트: '액세서리',
  스카프: '액세서리',
  주얼리: '액세서리',
  시계: '액세서리',
  선글라스: '액세서리',
}

export const getHomeViewData = async ({
  isAuthenticated = false,
}: GetHomeViewDataOptions = {}): Promise<HomeViewData> => {
  if (!HOME_API_ENABLED) {
    return homeMockData
  }

  // 로그인 시 /home과 /home/following을 동시에 호출한다. following은 실패해도 null(best-effort)이다.
  const [homeContent, followingContent] = await Promise.all([
    getHomeContent(),
    isAuthenticated ? getOptionalFollowingContent() : Promise.resolve(null),
  ])

  return toHomeViewData(homeContent, followingContent)
}

// 로그인 회원의 개인화 추천. 홈 본문과 따로 호출한다(인증 필요).
export const getHomeRecommendations = async (
  size = RECOMMENDATION_VISIBLE_COUNT,
): Promise<HomeRecommendedProductItem[]> => {
  if (!HOME_API_ENABLED) {
    // 폴백 화면 확인은 homeMockRecommendedProductsFallback으로 바꿔 본다.
    return homeMockRecommendedProductsMixed
  }

  const { data } = await http.get<ApiResponse<HomeRecommendationResponse>>(
    '/home/recommendations',
    { params: { size } },
  )

  return unwrapApiData(data).items.map((item) => ({
    ...toHomeProductCardItem(item.product),
    reasonType: item.reason.type,
    anchorProductId: item.reason.anchorProductId,
    anchorProductName: item.reason.anchorProductName,
  }))
}

// 로그인 회원의 개인화 라이브 추천. 홈 본문과 따로 호출한다(인증 필요).
export const getHomeLiveRecommendations = async (
  size = LIVE_RECOMMENDATION_VISIBLE_COUNT,
): Promise<HomeRecommendedLiveItem[]> => {
  if (!HOME_API_ENABLED) {
    // 콜드스타트 화면 확인은 homeMockRecommendedLivesColdStart로 바꿔 본다.
    return homeMockRecommendedLivesMixed
  }

  const { data } = await http.get<ApiResponse<HomeLiveRecommendationResponse>>(
    '/home/live-recommendations',
    { params: { size } },
  )

  return unwrapApiData(data).items.map((item) => ({
    ...toHomeLiveCardItem(item.live),
    reasonType: item.reason.type,
    matchType: item.reason.matchType,
    anchorProductId: item.reason.anchorProductId,
    anchorProductName: item.reason.anchorProductName,
  }))
}

const getHomeContent = async () => {
  const { data } = await http.get<ApiResponse<HomeContentResponse>>('/home', { skipAuth: true })

  return unwrapApiData(data)
}

const getFollowingContent = async () => {
  const { data } = await http.get<ApiResponse<FollowingContentResponse>>('/home/following')

  return unwrapApiData(data)
}

const getOptionalFollowingContent = async () => {
  try {
    return await getFollowingContent()
  } catch {
    return null
  }
}

const unwrapApiData = <T>(response: ApiResponse<T>) => {
  if (!response.success || !response.data) {
    throw new Error(response.error?.message ?? '홈 데이터를 불러오지 못했습니다.')
  }

  return response.data
}

const toHomeViewData = (
  homeContent: HomeContentResponse,
  followingContent: FollowingContentResponse | null,
): HomeViewData => {
  const categoryProductSections = homeContent.categoryProductSections?.length
    ? toMiddleCategoryProductSections(homeContent.categoryProductSections)
    : []
  const followedSellers = followingContent
    ? followingContent.empty
      ? []
      : (followingContent.followedSellers ?? []).map(toHomeFollowedSellerItem)
    : []

  return {
    liveNow: homeContent.liveNow.map(toHomeLiveCardItem),
    scheduledLives: homeContent.scheduledLives.map(toHomeLiveCardItem),
    directSaleProducts: homeContent.onSaleProducts.map(toHomeProductCardItem),
    upcomingAuctionProducts: homeContent.upcomingAuctionProducts.map(toHomeProductCardItem),
    followedSellers,
    categoryProductSections,
  }
}

const toHomeLiveCardItem = (live: HomeLiveCardResponse): HomeLiveCardItem => ({
  id: live.liveId,
  status: live.broadcastStatus,
  title: live.title,
  thumbnailUrl: live.thumbnailUrl,
  hostId: live.hostId,
  hostName: live.hostNickname,
  scheduledAt: live.scheduledAt ?? undefined,
  startedAt: live.startedAt ?? undefined,
  scheduledProductCount: live.productCount ?? undefined,
  viewerCount: live.viewerCount ?? undefined,
  reservationCount: live.reservationCount ?? undefined,
  categoryName: live.categoryName ?? undefined,
})

const toHomeProductCardItem = (product: HomeProductCardResponse): HomeProductCardItem => {
  const isAuction = product.auctionScheduled || product.sellType === 'AUCTION_SCHEDULED'

  return {
    id: product.productId,
    title: product.name,
    saleType: isAuction ? 'AUCTION' : 'DIRECT_SALE',
    saleStatus: toHomeProductSaleStatus(product),
    primaryImageUrl: product.thumbnailUrl,
    sellerName: product.sellerName ?? FALLBACK_SELLER_NAME,
    price: product.price ?? undefined,
    startingBid: product.startingBid ?? undefined,
    auctionStartsAt: product.auctionStartsAt ?? undefined,
    brandName: product.brand,
    categoryName: product.categoryName ?? undefined,
    isWished: product.isWished ?? false,
  }
}

const toHomeFollowedSellerItem = (
  seller: HomeFollowedSellerResponse,
): HomeFollowedSellerItem => ({
  id: seller.sellerId,
  liveId: seller.liveId ?? undefined,
  name: seller.sellerName,
  profileImageUrl: seller.profileImageUrl,
  coverImageUrl: seller.coverImageUrl,
  specialty: '',
  followerCount: seller.followerCount,
  followingCount: seller.followingCount ?? 0,
  newProductCount: seller.productCount,
  liveCount: seller.liveCount ?? 0,
  liveStatus: seller.liveStatus ?? undefined,
  liveTitle: seller.liveTitle ?? undefined,
  liveAt: seller.liveAt ?? undefined,
})

const toMiddleCategoryProductSections = (
  sections: HomeCategoryProductSectionResponse[],
): HomeCategoryProductSection[] => {
  const sectionProducts = sections.flatMap((section) =>
    section.products.map((product) => ({
      product,
      categoryName:
        toMiddleCategoryName(product.categoryName) ?? toMiddleCategoryName(section.categoryName),
    })),
  )
  const seenProductIds = new Set<number>()
  const productsByCategoryName = new Map<string, HomeProductCardItem[]>()

  sectionProducts.forEach(({ product, categoryName }) => {
    if (!categoryName || seenProductIds.has(product.productId)) {
      return
    }

    seenProductIds.add(product.productId)
    const products = productsByCategoryName.get(categoryName) ?? []

    if (products.length < CATEGORY_SECTION_PRODUCT_LIMIT) {
      products.push(toHomeProductCardItem(product))
      productsByCategoryName.set(categoryName, products)
    }
  })

  return MIDDLE_CATEGORY_ORDER.flatMap((categoryName) => {
    const products = productsByCategoryName.get(categoryName) ?? []

    return {
      id: toCategorySectionId(categoryName),
      title: categoryName,
      categoryName,
      products,
    }
  })
}

const toMiddleCategoryName = (categoryName?: string | null) => {
  if (!categoryName) {
    return null
  }

  if (MIDDLE_CATEGORY_NAMES.has(categoryName)) {
    return categoryName
  }

  return SMALL_CATEGORY_TO_MIDDLE_CATEGORY[categoryName] ?? null
}

const toCategorySectionId = (categoryName: string) =>
  categoryName
    .replace(/\s+/g, '-')
    .replace(/[^\w가-힣/-]/g, '')
    .toLowerCase()

const toHomeProductSaleStatus = (product: HomeProductCardResponse): HomeProductSaleStatus => {
  if (product.auctionScheduled || product.sellType === 'AUCTION_SCHEDULED') {
    return 'AUCTION_SCHEDULED'
  }

  return product.sellStatus
}

// 홈 화면 view model입니다.
// API 응답은 domains/home/api adapter에서 이 화면 모델로 변환합니다.

export type HomeLiveStatus = 'LIVE' | 'SCHEDULED'

export interface HomeLiveCardItem {
  id: number
  status: HomeLiveStatus
  title: string
  thumbnailUrl: string
  hostId: number
  hostName: string
  scheduledAt?: string
  startedAt?: string
  scheduledProductCount?: number
  viewerCount?: number
  reservationCount?: number
  categoryName?: string
}

export type HomeProductSaleType = 'DIRECT_SALE' | 'AUCTION'
export type HomeProductSaleStatus = 'ON_SALE' | 'AUCTION_SCHEDULED' | 'RESERVED' | 'SOLD_OUT'

export interface HomeProductCardItem {
  id: number
  title: string
  saleType: HomeProductSaleType
  saleStatus: HomeProductSaleStatus
  primaryImageUrl: string
  sellerName: string
  price?: number
  startingBid?: number
  auctionStartsAt?: string
  brandName?: string
  categoryName?: string
  isWished?: boolean
}

export interface HomeFollowedSellerItem {
  id: number
  liveId?: number
  name: string
  profileImageUrl: string
  coverImageUrl: string
  specialty: string
  followerCount: number
  followingCount: number
  newProductCount: number
  liveCount: number
  liveStatus?: HomeLiveStatus
  liveTitle?: string
  liveAt?: string
}

// 추천 근거 유형 — BE `RecommendationReasonResponse`(REC-001) 기준
export type HomeRecommendationReasonType =
  | 'BID'
  | 'PURCHASE'
  | 'TRYON'
  | 'WISH'
  | 'INTEREST'
  | 'POPULAR'
  | 'LATEST'

export interface HomeRecommendedProductItem extends HomeProductCardItem {
  // BE `RecommendationReasonResponse`(REC-001) 기준
  // BE가 새 값을 더해도 깨지지 않게 문자열도 받는다. 모르는 값은 toRecommendationHeader가 건너뛴다.
  reasonType: HomeRecommendationReasonType | string
  anchorProductId: number | null
  anchorProductName: string | null
}

// 추천 라이브 근거 유형 — BE `LiveRecommendationReasonResponse`(REC-001, CH005) 기준
export type HomeLiveRecommendationReasonType =
  | 'BID'
  | 'PURCHASE'
  | 'TRYON'
  | 'WISH'
  | 'FOLLOWING'
  | 'LIVE_NOW'
  | 'UPCOMING'

// 근거 상품과 편성 상품의 관계 — EXACT: 근거 상품 그 자체가 편성됨, SIMILAR: 비슷한 상품이 편성됨
export type HomeLiveRecommendationMatchType = 'EXACT' | 'SIMILAR'

export interface HomeRecommendedLiveItem extends HomeLiveCardItem {
  // BE `LiveRecommendationReasonResponse`(REC-001, CH005) 기준
  // BE가 새 값을 더해도 깨지지 않게 문자열도 받는다. 모르는 값은 근거 문구 없이 카드만 보인다.
  reasonType: HomeLiveRecommendationReasonType | string
  matchType: HomeLiveRecommendationMatchType | string | null
  anchorProductId: number | null
  anchorProductName: string | null
}

export interface HomeCategoryProductSection {
  id: string
  title: string
  categoryName: string
  products: HomeProductCardItem[]
}

export interface HomePopularHostLive {
  live: HomeLiveCardItem
  hostFollowerCount: number
}

export interface HomeViewData {
  liveNow: HomeLiveCardItem[]
  scheduledLives: HomeLiveCardItem[]
  directSaleProducts: HomeProductCardItem[]
  upcomingAuctionProducts: HomeProductCardItem[]
  followedSellers: HomeFollowedSellerItem[]
  categoryProductSections: HomeCategoryProductSection[]
}

// 홈 추천 섹션 상태: 비로그인(idle) / 불러오는 중 / 표시 / 숨김(0건·실패)
export type HomeRecommendationStatus = 'idle' | 'loading' | 'ready' | 'hidden'

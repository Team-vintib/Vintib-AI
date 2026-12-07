# CH007 — 라이브 채팅 답변용 상품 정보 전달 (LIVE-007)

> 상태: **구현 완료·병합 (2026-12-07, PR #32)** — 배포만 남았다(AI 먼저). AI 쪽 짝은 `docs/plans/AI/CH042-chat-agent.md` 2.15.
> 요청 문서: `docs/requests/BE/051-chat-agent-product-fields.md` — 반영해서 삭제했다.
> 근거 코드: `origin/develop-BE` `d0751f67`(2026-12-07 확인).

## 배경/목표

AI가 채팅 질문 1건에 상품 정보로 바로 답한다(CH042 1단계). 지금 BE가 AI에 넘기는 상품 정보는 편성 때 보내는
한 줄 문장(`buildSeedContent`)이다. 그래서 문장에 없는 값(사이즈 표기, 색상, 하자)은 답하지 못한다. 상품이
여러 개 편성된 방송에서는 어느 상품을 묻는지 몰라 대부분 기권한다. BE가 이미 가진 값을 필드로 넘겨 이 두 가지를
푼다. 새 테이블, 새 화면은 없다.

## 작업 내용

1. **seed를 필드로 보낸다.** `AiClient.seedChatRagDocument`의 요청 본문 `SeedChatDocumentRequest`를 필드형으로 바꾼다.
   - 본문(snake_case, 전부 선택): `product_id`, `title`, `brand`, `condition_grade`, `material`,
     `measurements`(부위 → cm 정수), `price`, `sale_type`, `size_label`, `color`, `defect_summary`, `description`.
   - `content`(한 줄 문장)는 보내지 않는다. `buildSeedContent`는 지운다. 같은 형식의 문장은 AI가 필드로 만든다.
   - `ProductQueryPort.ProductCard`에 `sizeLabel`, `color`, `description`을 더하고 `ProductQueryAdapter.findCards`가
     채운다. 세 값 모두 `Product`에 이미 있다. `defectSummary`는 지금 값(하자 목록을 ", "로 이은 것)을 그대로 쓴다.
   - `ProductCard`를 쓰는 다른 곳(`LiveProductResponse.of`)은 새 필드를 읽지 않으므로 응답이 바뀌지 않는다.
2. **판정 요청에 현재 상품을 싣는다.** `ModerateChatRequest`에 `@JsonProperty("current_product_id") Long currentProductId`를
   더한다. `ChatMessageService.moderateAndBlockIfNeeded`가 `message.getLive().getCurrentProductId()`를 넘긴다.
   - `sendMessage`가 이미 `findLive`로 읽은 `Live`라 추가 조회가 없다. 소개 중인 상품이 없으면 `null`을 보낸다.
3. **편성 해제를 AI에 알린다.** `AiClient.deleteChatProduct(liveId, productId)` →
   `DELETE /chat/lives/{liveId}/products/{productId}`. `LiveProductService.unlinkProduct` 끝에서 부른다.
   - 해제는 방송 시작 전(SCHEDULED)에만 된다(`findEditableLive`). 지금은 시작 전에 해제한 상품의 seed가 방송 내내
     답변 근거로 남는다.
   - 실패는 `seedChatRagDocument`처럼 `RestClientException`을 잡아 경고 로그만 남긴다. 해제 자체는 막지 않는다.
4. **편성된 상품을 고치면 seed를 다시 보낸다.** `ProductCommandService.updateProduct`는 판매 상태가 DRAFT, ON_SALE,
   AUCTION_SCHEDULED이면 수정을 허용한다. 그래서 방송 중인 정찰제 상품의 가격, 치수를 고칠 수 있다. 지금은 seed가
   편성 때 한 번만 가서, 고친 뒤에도 AI가 옛 값으로 답한다.
   - 상품 수정이 커밋된 뒤 `ProductUpdatedEvent(productId)`를 발행한다(`ProductDeletedEvent`와 같은 방식).
   - 라이브 쪽 리스너(`@TransactionalEventListener(phase = AFTER_COMMIT)`)가 그 상품이 끝나지 않은 방송
     (SCHEDULED, LIVE)에 편성돼 있으면 같은 seed 경로로 다시 보낸다. AI는 (방송, 상품)으로 덮어쓴다.
   - 상품을 지우면(`ProductDeletedEvent`) 같은 리스너가 3번의 해제 알림을 보낸다.

### 하지 않는 것

- **경매 상태는 BE 작업이 없다.** AI가 기존 `GET /api/lives/{liveId}/auctions/current`를 직접 부른다.
  `SecurityConfig`에서 `permitAll`이라 인증이 필요 없다.
- 정품 여부 값은 BE에 없다. 요청하지 않는다(AI는 정품 질문에 답하지 않는다).
- 답변을 받는 경로(`GET /chat/lives/{liveId}/answers` 폴링)는 그대로다. FE 변경도 없다.

### 배포 순서

**AI를 먼저 배포한다.** 새 AI는 필드 seed와 지금의 문장 seed를 둘 다 받고, `current_product_id`가 없는 판정 요청도
받는다. BE를 먼저 배포하면 지금의 AI가 `content` 없는 seed를 422로 거절해 근거 문서가 비게 된다.

## 구현 목록

- [x] `ProductCard`에 `sizeLabel`, `color`, `description` + `ProductQueryAdapter.findCards`
- [x] `SeedChatDocumentRequest` 필드형으로 교체, `LiveProductService.seedChatRagDocument`가 카드에서 채움, `buildSeedContent` 삭제
- [x] `ModerateChatRequest.currentProductId` + `ChatMessageService` 배선
- [x] `AiClient.deleteChatProduct` + `unlinkProduct`에서 호출
- [x] `ProductUpdatedEvent` 발행, 라이브 리스너에서 다시 seed / 삭제 때 해제 알림
- [x] 테스트: 직렬화 필드 이름(snake_case), 해제·수정 시 AI 호출 여부, AI 실패가 해제·수정을 막지 않음
- [x] `docs/requests/BE/051` 삭제
- [ ] AI 배포 확인 뒤 BE 배포

## 확인이 필요한 미결정 사항

- 없음. 필드 이름과 경로는 AI 쪽 CH042 2.15와 같다. 바꾸게 되면 두 문서를 함께 고친다.

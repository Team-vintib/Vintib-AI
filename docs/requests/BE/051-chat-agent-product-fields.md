# 라이브 채팅 답변용 상품 정보 전달 (LIVE-007)

- **요청자 파트 / 대상 파트**: AI → BE
- **배경/이유**: AI가 채팅 질문 1건에 상품 정보로 바로 답하는 기능을 넣었다(실측치수, 소재, 상태등급, 가격을
  모델 없이 등록 값 그대로 읽어 준다). 지금은 BE가 편성 때 보내는 한 줄 문장(`buildSeedContent`)을 AI가
  정해진 형식대로 다시 쪼개 읽는다. 그래서 문장에 없는 값(사이즈 표기, 색상, 하자)은 답하지 못한다. 상품이
  여러 개 편성된 방송에서는 어느 상품을 묻는지 알 수 없어 대부분 답하지 못한다.
- **관련 자료**: BE 계획 `docs/plans/BE/CH007-chat-agent-fields.md`(작업 방법), AI 계획
  `docs/plans/AI/CH042-chat-agent.md` 2.15(계약)

필드 이름과 경로는 확정이다(2026-12-07, BE 코드 확인 뒤 AI와 맞춤). 바꾸게 되면 CH007과 CH042 2.15를 함께 고친다.

## 먼저 알아둘 것

- **AI를 먼저 배포한다.** 지금 배포된 AI는 `content`가 없는 seed를 422로 거절한다.
- 1번이 반영되기 전에 `buildSeedContent`의 문장 형식을 바꾸면 AI가 오류 없이 답변만 멈춘다(카드로 읽지 못해
  기권한다). 형식을 바꿔야 하면 1번을 먼저 반영한다.

## 요청 내용

1. **seed를 필드로 보내기.** `POST /chat/lives/{liveId}/documents` 본문을 아래로 바꾼다. 전부 선택이다.
   - `product_id`, `title`, `brand`, `condition_grade`, `material`, `measurements`(부위 → cm 정수), `price`,
     `sale_type`, `size_label`, `color`, `defect_summary`, `description`
   - `content`는 보내지 않는다. 같은 방송·상품으로 다시 보내면 AI가 덮어쓴다.
2. **판정 요청에 현재 상품 싣기.** `POST /chat/moderate` 본문에 `current_product_id`(소개 중인 상품이 없으면 `null`).
3. **편성 해제 알리기.** `DELETE /chat/lives/{liveId}/products/{productId}`. 실패해도 해제는 막지 않는다.
4. **편성된 상품을 고치거나 지우면 알리기.** 고치면 1번 경로로 다시 보내고, 지우면 3번 경로를 부른다.
   끝나지 않은 방송(SCHEDULED, LIVE)에 편성된 상품만 해당한다.

## 확인 끝난 것 (BE 작업 없음)

- 경매 상태: AI가 기존 `GET /api/lives/{liveId}/auctions/current`를 부른다. 인증 없이 열려 있다.
- 정품 여부: BE에 값이 없다. 요청하지 않는다.
- 답변 전달: 지금처럼 `GET /chat/lives/{liveId}/answers` 폴링이다. 질문 1건에도 답변이 생긴다(`cluster_size` 1).
  같은 답은 300초 안에 다시 내지 않고, 방송 하나에서 분당 6건을 넘지 않는다.

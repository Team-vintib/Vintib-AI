# 라이브 채팅 답변용 상품 정보 전달 (LIVE-007)

- **요청자 파트 / 대상 파트**: AI → BE
- **배경/이유**: AI가 채팅 질문 1건에 상품 정보로 바로 답하는 기능을 넣었다(실측치수·소재·상태등급·가격,
  모델 없이 등록 값을 그대로 읽어 준다). 지금은 BE가 편성 때 보내는 한 줄 문장(`buildSeedContent`)을 AI가
  정해진 형식대로 다시 쪼개 읽는다. 문장에 없는 값(사이즈 표기, 색상, 하자)은 답하지 못하고, 상품이 여러 개
  편성된 방송에서는 어느 상품을 묻는지 알 수 없어 대부분 답하지 못한다.
- **관련 자료**: `docs/plans/AI/CH042-chat-agent.md` (1.10 "BE 요청 초안", 2.2~2.5), AI `app/chat/agent_card.py`

필드 이름과 경로는 전부 **제안**이다. BE가 확정한다. 1~5는 서로 독립이라 하나씩 반영돼도 쓸 수 있다.

## 먼저 알아둘 것 (지금 바로 해당)

AI가 `LiveProductService.buildSeedContent`의 문장 형식에 묶여 있다. 형식이 달라지면 오류 없이 답변만
멈춘다(카드로 읽지 못해 기권). **1번이 반영되기 전에 이 문장 형식을 바꾸게 되면 AI에 알려 달라.**

## 요청 내용

1. **seed를 필드로 나눠 보내기** — 기존 `POST /chat/lives/{liveId}/documents` 요청 본문에 선택 필드를 더한다.
   - `product_id`, `title`, `brand`, `condition_grade`, `material`, `measurements`(부위 → 값), `price`,
     `sale_type`. BE `ProductCard`에 이미 있는 값이다.
   - `content`(지금의 한 줄 문장)는 그대로 보내도 되고 빼도 된다. AI는 두 형식을 다 받는다.
   - 같은 방송·상품으로 다시 보내면 AI가 덮어쓴다.
2. **사이즈 표기와 색상 추가** — `size_label`, `color`. 지금 `ProductCard` 조회에 없는 값이다.
   - 수집한 질문 기준으로 사양 질문의 약 4할이 이 두 항목이다. 지금은 제목에 우연히 들어 있을 때만 답이 된다.
   - 색상이 코드값(`PURPLE` 등)이면 값의 종류를 알려 달라. AI가 한글 표시로 바꾼다.
3. **하자 요약 추가** — `defect_summary`. `ProductCard.defectSummary`에 이미 있는 값이다.
4. **현재 소개 중인 상품 알려 주기** — 방식은 둘 중 BE가 가능한 쪽.
   - (AI 추천) 판정 요청 `POST /chat/moderate` 본문에 `current_product_id`(없으면 null)를 싣는다.
     `ChatMessageService`가 AI를 부르기 전에 이미 `Live`를 읽으므로 추가 조회가 없다.
   - (대안) `Live.currentProductId`가 바뀔 때 AI에 알린다. 알림 하나가 빠지면 그 뒤로 계속 틀린 상품으로
     답하게 된다.
5. **편성 해제 때 AI에 알리기** — 지금 `unlinkProduct`는 AI를 부르지 않는다. 해제된 상품의 seed 문장이
   방송이 끝날 때까지 답변 근거로 남는다. 경로 제안: `DELETE /chat/lives/{liveId}/products/{productId}`.
   1번의 `product_id`가 있어야 AI가 그 상품의 문서를 골라 지울 수 있다.

## 확인 요청 (답만 주면 된다)

- 편성된 뒤에 상품 정보(가격·소재 등)를 고칠 수 있는가. 고칠 수 있다면 seed를 다시 보낼 수 있는가.
- 정품 여부에 해당하는 값이 BE에 있는가. 없으면 요청하지 않는다(AI는 정품 질문에 답하지 않는다).
- 경매 상태(입찰 단위, 시작가, 진행 상태): AI가 기존 `GET /api/lives/{liveId}/auctions/current`를 내부에서
  불러도 되는가(인증 방식 포함). 이 항목은 AI 쪽 방식이 아직 확정되지 않았다. 가능 여부만 먼저 알려 달라.

## AI 쪽 동작 (참고)

- 답변은 지금과 같은 경로로 나간다(`GET /chat/lives/{liveId}/answers` 폴링). BE·FE 변경이 없다.
- 질문 1건에도 답변이 생긴다(`cluster_size` 1). 지금의 폴링·저장 코드는 그대로 처리한다(2026-12-05 코드 확인).
- 같은 답은 300초 안에 다시 내지 않고, 방송 하나에서 분당 6건을 넘지 않는다.

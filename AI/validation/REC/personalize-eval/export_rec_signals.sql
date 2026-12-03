-- 개인화 추천 오프라인 평가용 실데이터 신호 내보내기(읽기 전용). 실행은 사용자가 직접 한다.
--
--   psql "<BE DB 접속 문자열>" -v salt='<임의 문자열>' -f export_rec_signals.sql
--
-- 결과: artifacts/signals.csv (member_hash, product_id, type, occurred_at). artifacts/는 gitignore다.
-- 규칙은 docs/requests/BE/047-personalized-recommendation.md 2.3과 같다.
--   - 대상 회원: 최근 90일 안에 신호가 하나라도 있는 회원
--   - 회원별로 유형마다 최근 100건을 모아 occurred_at 내림차순 100건으로 자른다
-- 회원 id는 md5(member_id || salt)로 바꾼다(pgcrypto 불필요). salt는 파일에 남기지 말 것.
--
-- 주의: psql의 \copy는 :'salt' 같은 변수 치환을 하지 않는다. 그래서 \copy 대신 CSV 출력 모드
-- (\pset format csv + \o)로 파일에 쓴다. DDL이 없어 읽기 전용 계정으로도 돌아간다(psql 12+).

\set ON_ERROR_STOP on
\if :{?salt}
\else
  \echo 'salt가 필요하다: psql ... -v salt=<임의 문자열> -f export_rec_signals.sql'
  \quit
\endif

SET TIME ZONE 'UTC';
\pset format csv
\o artifacts/signals.csv

WITH purchase AS (
    -- 구매·낙찰. 낙찰은 주문이 생기므로 여기서 잡힌다.
    SELECT o.buyer_id AS member_id, o.product_id, 'PURCHASE' AS type, o.created_at AS occurred_at
    FROM orders o
    WHERE o.status NOT IN ('CANCELED', 'REFUNDED')
),
bid_latest AS (
    -- 원했지만 못 가진 것만. 상품별 최신 입찰 1건.
    SELECT DISTINCT ON (b.bidder_id, a.product_id)
           b.bidder_id AS member_id, a.product_id, 'BID' AS type, b.created_at AS occurred_at
    FROM bid b
    JOIN auction a ON a.id = b.auction_id
    WHERE a.winner_id IS NULL OR a.winner_id <> b.bidder_id
    ORDER BY b.bidder_id, a.product_id, b.created_at DESC
),
tryon_latest AS (
    -- BE 확인 필요: BE/docs/db/schema.sql의 tryon_result에는 status 컬럼이 없다. 엔티티
    -- (TryOnResult.java)와 047 2.3에는 status(PENDING/PROCESSING/SUCCESS/FAILED)가 있어 그쪽을 따랐다.
    -- 실제 DB에 status 컬럼이 없으면 이 조건을 지운다.
    SELECT DISTINCT ON (t.member_id, t.product_id)
           t.member_id, t.product_id, 'TRYON' AS type, t.created_at AS occurred_at
    FROM tryon_result t
    WHERE t.deleted_at IS NULL AND t.status = 'SUCCESS'
    ORDER BY t.member_id, t.product_id, t.created_at DESC
),
wishlist AS (
    SELECT w.member_id, w.product_id, 'WISH' AS type, w.created_at AS occurred_at FROM wish w
),
all_signals AS (
    SELECT * FROM purchase
    UNION ALL SELECT * FROM bid_latest
    UNION ALL SELECT * FROM tryon_latest
    UNION ALL SELECT * FROM wishlist
),
target_members AS (
    SELECT DISTINCT member_id FROM all_signals WHERE occurred_at >= now() - interval '90 days'
),
per_type AS (
    SELECT s.*,
           row_number() OVER (PARTITION BY s.member_id, s.type ORDER BY s.occurred_at DESC) AS type_rank
    FROM all_signals s
    JOIN target_members m USING (member_id)
),
per_member AS (
    SELECT p.*,
           row_number() OVER (PARTITION BY p.member_id ORDER BY p.occurred_at DESC) AS member_rank
    FROM per_type p
    WHERE p.type_rank <= 100
)
SELECT md5(member_id::text || :'salt') AS member_hash,
       product_id,
       type,
       occurred_at
FROM per_member
WHERE member_rank <= 100
ORDER BY member_hash, occurred_at;

\o
\pset format aligned

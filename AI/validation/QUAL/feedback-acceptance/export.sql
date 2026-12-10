-- 품질검수 판매자 피드백 수용률(CH036 2-D)용 내보내기. 읽기 전용이며 실행은 사용자가 직접 한다.
--
--   cd AI/validation/QUAL/feedback-acceptance
--   mkdir -p artifacts
--   psql "<BE DB 접속 문자열>" -f export.sql
--
-- 결과: artifacts/quality_feedback.csv. artifacts/는 gitignore다.
-- 한 줄 = 검수 결과의 finding 1건. 하자가 0건인 상품도 finding 칸이 빈 한 줄로 남는다(상품 수 집계용).
--
-- 식별자: 회원 id는 내보내지 않는다. 상품 id 대신 이 내보내기 안에서만 쓰는 순번(product_seq)을
-- 무작위 순서로 매긴다. 순번은 실행마다 바뀌고 상품 id 순서와도 무관하다. finding key(예:
-- stain_0_4_1)는 SQL 안에서 제외 여부를 맞추는 데만 쓰고 내보내지 않는다.
--
-- 컬럼명은 엔티티 BE/src/main/java/com/ssafy/backend/product/entity/Product.java 기준이다.
-- BE 확인 필요: BE/docs/db/schema.sql에는 quality_inspection_status·quality_inspection_result·
-- excluded_quality_finding_keys가 아직 없다. 실제 DB 컬럼명이 다르면 이 파일의 이름만 바꾼다.
--
-- 제외 기록의 뜻(FE productApi.ts 기준, BE 확인 필요):
--   excluded_quality_finding_keys가 배열이면 판매자가 검수 결과를 보고 제출한 상품이다(빈 배열 =
--   모두 인정). NULL이면 제외 기록이 없는 상품(시드·제출 전 등)이라 수용률 분모에 넣지 않는다.
--
-- \copy 대신 CSV 출력 모드(\pset format csv + \o)로 쓴다(CH038 export_rec_signals.sql과 같은 방식).
-- DDL이 없어 읽기 전용 계정으로도 돌아간다(psql 12+).

\set ON_ERROR_STOP on

SET TIME ZONE 'UTC';
\pset format csv
\o artifacts/quality_feedback.csv

WITH inspected AS MATERIALIZED (
    -- MATERIALIZED: random() 순번을 한 번만 매기고 아래 두 CTE가 같은 순번을 보게 한다.
    SELECT row_number() OVER (ORDER BY random()) AS product_seq,
           p.quality_inspection_result AS result,
           CASE WHEN jsonb_typeof(p.excluded_quality_finding_keys) = 'array'
                THEN p.excluded_quality_finding_keys END AS excluded_keys
    FROM product p
    WHERE p.deleted_at IS NULL
      AND p.quality_inspection_status = 'COMPLETED'
      AND jsonb_typeof(p.quality_inspection_result -> 'findings') = 'array'
      -- 2-B의 embedding_only는 BE가 상태를 저장하지 않는다(052). 혹시 저장돼도 하자 판정이 없어 뺀다.
      AND COALESCE(p.quality_inspection_result ->> 'mode', 'full') <> 'embedding_only'
),
findings AS (
    SELECT i.product_seq, i.excluded_keys, f.value AS finding
    FROM inspected i
    LEFT JOIN LATERAL jsonb_array_elements(i.result -> 'findings') AS f(value) ON true
),
unmatched AS (
    -- 결과에 없는 key를 가리키는 제외 기록(재검수로 결과가 바뀐 경우 등). 수용률에는 들어가지 않고
    -- 집계 스크립트가 경고로만 출력한다.
    SELECT i.product_seq, count(*) AS n
    FROM inspected i
    CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE(i.excluded_keys, '[]'::jsonb)) AS k(key)
    WHERE NOT EXISTS (
        SELECT 1
        FROM jsonb_array_elements(i.result -> 'findings') AS f(value)
        WHERE f.value ->> 'key' = k.key
    )
    GROUP BY i.product_seq
)
SELECT f.product_seq,
       (f.excluded_keys IS NOT NULL) AS reviewed,
       COALESCE(u.n, 0) AS unmatched_excluded_keys,
       f.finding ->> 'defect_type' AS defect_type,
       f.finding ->> 'status' AS status,
       f.finding ->> 'severity' AS severity,
       (f.finding ->> 'confidence')::numeric AS confidence,
       CASE WHEN f.finding IS NULL OR f.excluded_keys IS NULL THEN NULL
            ELSE f.excluded_keys ? (f.finding ->> 'key') END AS excluded
FROM findings f
LEFT JOIN unmatched u USING (product_seq)
ORDER BY f.product_seq, defect_type, status, severity, confidence;

\o
\pset format aligned

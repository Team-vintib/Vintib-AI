"""GMS 데이터 수집 스크립트(`scripts/capture_gms_data.py`) 테스트(CH040).

**네트워크·실제 키에 닿지 않는다.** `generate`(= `gms.generate_content`)를 가짜 함수로, 입력 소스
(`corpus_loader`/`brand_loader`)를 고정값으로 주입한다(`AI/CLAUDE.md` 하드 룰).
"""

import json

import pytest

from app.pricing import gms
from scripts import capture_gms_data as capture
from scripts.capture_gms_data import CorpusRow, main

FAKE_KEY = "fake-key-do-not-leak-0123"

ROWS = [
    CorpusRow(product_id=1, title="폭스헤드 니트 그레이", brand_id=10),
    CorpusRow(product_id=2, title="  폭스헤드   니트 그레이 ", brand_id=10),  # 공백만 다른 중복
    CorpusRow(product_id=3, title="501 데님", brand_id=20),
    CorpusRow(product_id=4, title="무브랜드 셔츠", brand_id=None),
]
BRANDS = {10: "메종키츠네", 20: "리바이스"}


def _grounded(text: str) -> dict:
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": text}]},
                "finishReason": "STOP",
                "groundingMetadata": {"webSearchQueries": ["q"]},
            }
        ]
    }


COMPS_TEXT = '[{"title": "리스팅 제목 A", "price": 50000, "is_used": true}]'


class FakeGms:
    """호출을 기록하고, `script`가 있으면 그 순서대로 응답/예외를 돌려준다."""

    def __init__(self, script=None):
        self.calls: list[dict] = []
        self._script = list(script or [])

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self._script:
            step = self._script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        if kwargs["use_search"]:
            return _grounded(COMPS_TEXT)
        return {
            "candidates": [{"content": {"parts": [{"text": '{"brand": "B", "keywords": ["k"]}'}]}}]
        }


def run(tmp_path, *args, generate=None, rows=ROWS, brands=BRANDS, api_key=FAKE_KEY, sleep=None):
    return main(
        ["--out-dir", str(tmp_path), "--sleep", "0", *args],
        generate=generate or FakeGms(),
        corpus_loader=lambda: rows,
        brand_loader=lambda: brands,
        api_key=api_key,
        sleep=sleep or (lambda _s: None),
    )


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class TestPlan:
    def test_default_is_plan_only_with_zero_calls(self, tmp_path, capsys):
        fake = FakeGms()
        assert run(tmp_path, generate=fake) == 0

        out = capsys.readouterr().out
        assert fake.calls == []
        assert list(tmp_path.iterdir()) == []  # 파일도 안 만든다
        assert "GMS 호출 0건" in out
        assert "gemini-3.5-flash" in out

    def test_counts_dedup_and_search_split(self, tmp_path, capsys):
        run(tmp_path, "--phase", "A,B,C")
        out = capsys.readouterr().out
        # A: 폭스헤드(공백 중복 제거) + 501 + 무브랜드 = 3, B 동일 3, C: 브랜드 2 x 6종 = 12
        assert "A         3         0         3  검색 포함" in out
        assert "B         3         0         3  검색 없음" in out
        assert "C        12         0        12  검색 포함" in out
        assert "검색 포함 15건 + 검색 없음 3건 = 18건" in out

    def test_grid_orders_brands_by_registered_count(self):
        tasks = capture.build_phase_c(ROWS, BRANDS)
        assert tasks[0].origin.startswith("grid:메종키츠네|")  # 상품 2건 > 1건
        assert len(tasks) == 12

    def test_query_uses_build_query_with_brand(self):
        tasks = capture.build_phase_a(ROWS, BRANDS)
        assert tasks[0].key == "메종키츠네 폭스헤드 니트 그레이"
        assert tasks[0].origin == "product:1"

    def test_phase_order_is_fixed(self):
        assert capture.parse_phases("D,B,A") == ["A", "B", "D"]


class TestExecuteGuards:
    def test_execute_without_max_calls_errors(self, tmp_path):
        fake = FakeGms()
        with pytest.raises(SystemExit):
            run(tmp_path, "--execute", generate=fake)
        assert fake.calls == []

    def test_execute_with_empty_key_errors(self, tmp_path):
        fake = FakeGms()
        with pytest.raises(SystemExit):
            run(tmp_path, "--execute", "--max-calls", "5", generate=fake, api_key="  ")
        assert fake.calls == []

    def test_unknown_phase_rejected(self, tmp_path):
        with pytest.raises(SystemExit):
            run(tmp_path, "--phase", "E")


class TestExecute:
    def test_cap_stops_and_logs(self, tmp_path):
        fake = FakeGms()
        run(tmp_path, "--phase", "A,B", "--execute", "--max-calls", "4", generate=fake)

        assert len(fake.calls) == 4
        log = read(tmp_path / "run_log.jsonl")[-1]
        assert log["stop_reason"] == "max_calls"
        assert log["total_calls"] == 4
        assert log["per_phase"]["A"] == {"planned": 3, "actual": 3, "errors": 0, "retries": 0}
        assert log["per_phase"]["B"]["actual"] == 1

    def test_phases_run_in_order_with_search_flags_and_registry_model(self, tmp_path):
        fake = FakeGms()
        run(tmp_path, "--phase", "B,A", "--execute", "--max-calls", "100", generate=fake)
        flags = [c["use_search"] for c in fake.calls]
        assert flags == [True] * 3 + [False] * 3
        assert {c["model"] for c in fake.calls} == {"gemini-3.5-flash"}
        assert all(c["api_key"] == FAKE_KEY for c in fake.calls)

    def test_raw_response_saved_verbatim(self, tmp_path):
        raw = _grounded(COMPS_TEXT)
        run(
            tmp_path,
            "--phase",
            "A",
            "--execute",
            "--max-calls",
            "1",
            generate=FakeGms([raw]),
        )
        record = read(tmp_path / "comps_raw.jsonl")[0]
        assert record["response"] == raw
        assert record["ok"] is True and record["status"] == 200
        assert record["query"] == "메종키츠네 폭스헤드 니트 그레이"
        assert record["origin"] == "product:1"
        assert record["model"] == "gemini-3.5-flash"
        assert record["called_at"].endswith("+00:00")

    def test_attr_label_parsed(self, tmp_path):
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "1")
        record = read(tmp_path / "attr_labels.jsonl")[0]
        assert record["name"] == "폭스헤드 니트 그레이"
        assert record["parsed_brand"] == "B"
        assert record["parsed_keywords"] == ["k"]

    def test_resume_skips_captured(self, tmp_path):
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "2")
        fake = FakeGms()
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 1  # 3건 중 2건은 이미 받음
        assert len(read(tmp_path / "comps_raw.jsonl")) == 3

    def test_plan_shows_captured_count(self, tmp_path, capsys):
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "2")
        capsys.readouterr()
        run(tmp_path, "--phase", "A")
        assert "A         3         2         1  검색 포함" in capsys.readouterr().out

    def test_failed_calls_are_retried_on_resume(self, tmp_path):
        run(
            tmp_path,
            "--phase",
            "A",
            "--execute",
            "--max-calls",
            "1",
            generate=FakeGms([gms.GmsError("boom", status=500)]),
        )
        assert read(tmp_path / "comps_raw.jsonl")[0]["ok"] is False
        fake = FakeGms()
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 3

    def test_phase_d_labels_listing_titles_once(self, tmp_path):
        fake = FakeGms()
        run(tmp_path, "--phase", "A,D", "--execute", "--max-calls", "100", generate=fake)
        d_calls = [c for c in fake.calls if not c["use_search"]]
        # A 3건이 모두 같은 제목 하나를 돌려줌 → 중복 제거로 D는 1건
        assert len(d_calls) == 1
        assert "리스팅 제목 A" in d_calls[0]["prompt"]
        labels = read(tmp_path / "attr_labels.jsonl")
        assert labels[0]["origin"].startswith("listing:")

    def test_phase_d_skips_names_already_labeled_in_b(self, tmp_path):
        text = '[{"title": "501 데님", "price": 1000}]'
        fake = FakeGms([_grounded(text)] * 3)
        run(tmp_path, "--phase", "A,B,D", "--execute", "--max-calls", "100", generate=fake)
        names = [r["name"] for r in read(tmp_path / "attr_labels.jsonl")]
        assert names.count("501 데님") == 1


class TestConsecutiveAuthErrors:
    def test_three_consecutive_401_stops(self, tmp_path):
        fake = FakeGms([gms.GmsError("auth", status=401)] * 10)
        code = run(tmp_path, "--phase", "C", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 3
        assert code == 1
        log = read(tmp_path / "run_log.jsonl")[-1]
        assert log["stop_reason"] == "auth_quota_errors"
        assert log["per_phase"]["C"]["errors"] == 3

    def test_mixed_auth_statuses_count_together(self, tmp_path):
        # 429는 재시도 2번까지 실패해야 1건으로 센다 — 401, 429 x3, 403이면 세 건 연속.
        errors = [gms.GmsError("a", status=401)]
        errors += [gms.GmsError("b", status=429)] * 3
        errors += [gms.GmsError("c", status=403)]
        fake = FakeGms(errors)
        run(tmp_path, "--phase", "C", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 5
        assert read(tmp_path / "run_log.jsonl")[-1]["stop_reason"] == "auth_quota_errors"

    def test_non_consecutive_does_not_stop(self, tmp_path):
        script = [
            gms.GmsError("a", status=401),
            gms.GmsError("a", status=401),
            _grounded(COMPS_TEXT),  # 성공이 끼면 카운터 리셋
            gms.GmsError("a", status=401),
            gms.GmsError("a", status=401),
        ]
        fake = FakeGms(script)
        run(tmp_path, "--phase", "C", "--execute", "--max-calls", "5", generate=fake)
        log = read(tmp_path / "run_log.jsonl")[-1]
        assert len(fake.calls) == 5
        assert log["stop_reason"] == "max_calls"

    def test_other_errors_logged_and_continue(self, tmp_path):
        fake = FakeGms([gms.GmsError("5xx", status=500), RuntimeError("weird")])
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "100", generate=fake)
        records = read(tmp_path / "comps_raw.jsonl")
        assert len(records) == 3
        assert [r["ok"] for r in records] == [False, False, True]
        assert records[0]["status"] == 500
        assert read(tmp_path / "run_log.jsonl")[-1]["stop_reason"] == "completed"


def test_key_not_written_to_any_output(tmp_path, capsys):
    run(tmp_path, "--execute", "--max-calls", "100")
    for path in tmp_path.iterdir():
        assert FAKE_KEY not in path.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert FAKE_KEY not in captured.out + captured.err


class TestFileInput:
    """`--products-file`/`--brands-file`: DB·BE 로더를 절대 부르지 않는다."""

    @staticmethod
    def _write(tmp_path):
        products = tmp_path / "products.jsonl"
        brands = tmp_path / "brands.jsonl"
        lines = [
            {
                "product_id": 1,
                "origin": "seed_product:1",
                "title": "Levi's 501 데님 자켓",
                "brand": None,
                "category": "OUTER_JACKET",
            },
            {
                "product_id": 2,
                "origin": "seed_product:2",
                "title": "무지 티셔츠",
                "brand": "Nike",
                "category": None,
            },
            {
                "product_id": 3,
                "origin": "seed_product:3",
                "title": "나이키 에어 후디",
                "brand": None,
                "category": "TOP_KNIT",
            },
        ]
        products.write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8"
        )
        bl = [
            {"brand_id": 1, "name": "프라다", "name_en": "Prada"},
            {"brand_id": 2, "name": "리바이스", "name_en": "Levi's"},
            {"brand_id": 3, "name": "나이키", "name_en": "Nike"},
        ]
        brands.write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in bl), encoding="utf-8"
        )
        return products, brands

    @staticmethod
    def _boom(*_a, **_k):
        raise AssertionError("파일 입력인데 DB/BE 로더를 불렀다")

    def _run(self, tmp_path, *args):
        products, brands = self._write(tmp_path)
        return main(
            [
                "--out-dir",
                str(tmp_path / "out"),
                "--products-file",
                str(products),
                "--brands-file",
                str(brands),
                *args,
            ],
            generate=FakeGms(),
            corpus_loader=self._boom,
            brand_loader=self._boom,
            api_key=FAKE_KEY,
            sleep=lambda _s: None,
        )

    def test_never_calls_db_or_be_loaders_and_shows_source(self, tmp_path, capsys):
        assert self._run(tmp_path, "--phase", "A,B,C") == 0
        out = capsys.readouterr().out
        assert "입력: 상품 파일(" in out and "브랜드 파일(" in out

    def test_phase_a_queries_and_origins(self, tmp_path):
        from app.pricing import comps
        from app.quality.schemas import GarmentCategory

        products, brands = self._write(tmp_path)
        rows = capture.load_corpus_file(products)
        names, _aliases = capture.load_brands_file(brands)
        tasks = capture.build_phase_a(rows, names)
        assert tasks[0].key == comps.build_query(
            "Levi's 501 데님 자켓", None, GarmentCategory.outer_jacket
        )
        assert tasks[1].key == comps.build_query("무지 티셔츠", "Nike", None)
        assert [t.origin for t in tasks] == ["seed_product:1", "seed_product:2", "seed_product:3"]
        assert [t.origin for t in capture.build_phase_b(rows)] == [t.origin for t in tasks]

    def test_phase_c_orders_by_title_mentions(self, tmp_path):
        products, brands = self._write(tmp_path)
        rows = capture.load_corpus_file(products)
        names, aliases = capture.load_brands_file(brands)
        tasks = capture.build_phase_c(rows, names, aliases)
        # 나이키: 제목 1건(나이키 에어) + brand 필드는 무시 -> 1, 리바이스: 제목에 Levi's 1건, 프라다 0건
        order = list(dict.fromkeys(t.origin.split("|")[0] for t in tasks))
        assert order == ["grid:리바이스", "grid:나이키", "grid:프라다"]

    def test_missing_file_is_parser_error(self, tmp_path):
        with pytest.raises(SystemExit):
            main(["--out-dir", str(tmp_path), "--products-file", str(tmp_path / "nope.jsonl")])

    def test_one_file_only_uses_loader_for_other(self, tmp_path):
        products, _ = self._write(tmp_path)
        code = main(
            ["--out-dir", str(tmp_path / "o"), "--products-file", str(products), "--phase", "A"],
            corpus_loader=self._boom,
            brand_loader=lambda: BRANDS,
        )
        assert code == 0


# --- CH040 보강 2 ---------------------------------------------------------------


def _attr(text: str, finish: str = "STOP") -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}]}


EMPTY_COMPS = _grounded("[]")


def _write_lines(path, records):
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8"
    )


class TestAttrRawAndResume:
    def test_raw_response_finish_reason_and_timeout_saved(self, tmp_path):
        raw = _attr('{"brand": "B", "keywords": ["k"]}')
        fake = FakeGms([raw])
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "1", generate=fake)
        record = read(tmp_path / "attr_labels.jsonl")[0]
        assert record["response"] == raw
        assert record["finish_reason"] == "STOP"
        assert record["attempts"] == 1
        assert fake.calls[0]["timeout"] == capture.ATTR_TIMEOUT_SECONDS == 60.0
        # 출력 한도는 운영 설정 그대로
        assert fake.calls[0]["max_output_tokens"] == 2048

    def test_search_calls_keep_registry_timeout(self, tmp_path):
        fake = FakeGms()
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "1", generate=fake)
        assert fake.calls[0]["timeout"] == 90.0

    @pytest.mark.parametrize(
        "response",
        [
            _attr('{"brand": "Brunello'),  # 잘린 JSON
            _attr('{"brand": "B", "keywords": []}'),  # 키워드 없음
            _attr('{"brand": "B", "keywords": ["k"]}', finish="MAX_TOKENS"),  # 한도에서 끊김
            _attr("Wait, size 270 was kept here"),  # 추론 문장
        ],
    )
    def test_unusable_response_is_called_again(self, tmp_path, response):
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "1", generate=FakeGms([response]))
        assert read(tmp_path / "attr_labels.jsonl")[0]["ok"] is True
        fake = FakeGms()
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 3  # 쓸 수 없던 1건도 다시 부른다

    def test_usable_response_is_skipped(self, tmp_path):
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "1")
        fake = FakeGms()
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 2

    def test_old_records_without_raw_use_saved_keywords(self, tmp_path):
        base = {"origin": "o", "phase": "B", "ok": True, "response_text": ""}
        _write_lines(
            tmp_path / "attr_labels.jsonl",
            [
                {**base, "name": "폭스헤드 니트 그레이", "parsed_keywords": None},
                {**base, "name": "501 데님", "parsed_keywords": ["501"]},
            ],
        )
        fake = FakeGms()
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "100", generate=fake)
        prompts = [c["prompt"] for c in fake.calls]
        assert len(prompts) == 2
        assert not any("'501 데님'" in p for p in prompts)

    def test_plan_counts_unusable_responses(self, tmp_path, capsys):
        run(
            tmp_path,
            "--phase",
            "B",
            "--execute",
            "--max-calls",
            "1",
            generate=FakeGms([_attr("{")]),
        )
        capsys.readouterr()
        run(tmp_path, "--phase", "B")
        out = capsys.readouterr().out
        assert "B         3         0         3  검색 없음" in out
        assert "쓸 수 없는 응답(파싱 실패·키워드 없음): B 1개" in out


class TestRetryEmpty:
    def test_empty_queries_skipped_by_default(self, tmp_path, capsys):
        run(
            tmp_path,
            "--phase",
            "A",
            "--execute",
            "--max-calls",
            "1",
            generate=FakeGms([EMPTY_COMPS]),
        )
        capsys.readouterr()
        fake = FakeGms()
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "100", generate=fake)
        assert len(fake.calls) == 2
        out = capsys.readouterr().out
        assert (
            "매물 0건 쿼리: A 1개 (다시 부를 수 있는 것 1개 — --retry-empty를 주면 다시 부름)"
            in out
        )

    def test_retry_empty_calls_empty_query_once_more_only(self, tmp_path):
        run(
            tmp_path,
            "--phase",
            "A",
            "--execute",
            "--max-calls",
            "3",
            generate=FakeGms([EMPTY_COMPS]),
        )
        fake = FakeGms([EMPTY_COMPS])
        run(
            tmp_path,
            "--phase",
            "A",
            "--retry-empty",
            "--execute",
            "--max-calls",
            "100",
            generate=fake,
        )
        assert len(fake.calls) == 1
        assert "메종키츠네 폭스헤드 니트 그레이" in fake.calls[0]["prompt"]
        # 두 번째도 0건이면 더 부르지 않는다
        again = FakeGms()
        run(
            tmp_path,
            "--phase",
            "A",
            "--retry-empty",
            "--execute",
            "--max-calls",
            "100",
            generate=again,
        )
        assert again.calls == []
        assert len(read(tmp_path / "comps_raw.jsonl")) == 4  # 기존 줄은 지우지 않고 덧붙인다
        assert read(tmp_path / "run_log.jsonl")[-1]["retry_empty"] is True

    def test_retry_empty_ignores_nonempty_queries(self, tmp_path):
        run(tmp_path, "--phase", "A", "--execute", "--max-calls", "3")
        fake = FakeGms()
        run(
            tmp_path,
            "--phase",
            "A",
            "--retry-empty",
            "--execute",
            "--max-calls",
            "100",
            generate=fake,
        )
        assert fake.calls == []


class TestRateLimitRetry:
    def test_429_then_success_retries_with_delays(self, tmp_path):
        slept: list[float] = []
        fake = FakeGms([gms.GmsError("rl", status=429), gms.GmsError("rl", status=429)])
        run(
            tmp_path,
            "--phase",
            "B",
            "--execute",
            "--max-calls",
            "3",
            generate=fake,
            sleep=slept.append,
        )
        assert slept == [30.0, 60.0]
        assert len(fake.calls) == 3
        records = read(tmp_path / "attr_labels.jsonl")
        assert len(records) == 1  # 재시도는 한 줄로 남는다
        assert records[0]["ok"] is True and records[0]["attempts"] == 3
        log = read(tmp_path / "run_log.jsonl")[-1]
        assert log["per_phase"]["B"] == {"planned": 3, "actual": 3, "errors": 0, "retries": 2}
        assert log["total_calls"] == 3 and log["stop_reason"] == "max_calls"

    def test_429_gives_up_after_two_retries(self, tmp_path):
        fake = FakeGms([gms.GmsError("rl", status=429)] * 3)
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "100", generate=fake)
        records = read(tmp_path / "attr_labels.jsonl")
        assert records[0]["ok"] is False and records[0]["status"] == 429
        assert records[0]["attempts"] == 3
        assert len(fake.calls) == 5  # 첫 건 3번 + 나머지 2건
        assert read(tmp_path / "run_log.jsonl")[-1]["per_phase"]["B"]["errors"] == 1

    def test_retry_counts_against_max_calls(self, tmp_path):
        fake = FakeGms([gms.GmsError("rl", status=429)] * 3)
        run(tmp_path, "--phase", "B", "--execute", "--max-calls", "2", generate=fake)
        assert len(fake.calls) == 2
        assert read(tmp_path / "attr_labels.jsonl")[0]["attempts"] == 2

    def test_auth_errors_are_not_retried(self, tmp_path):
        slept: list[float] = []
        fake = FakeGms([gms.GmsError("auth", status=401)])
        run(
            tmp_path,
            "--phase",
            "B",
            "--execute",
            "--max-calls",
            "1",
            generate=fake,
            sleep=slept.append,
        )
        assert len(fake.calls) == 1 and slept == []

    def test_three_final_429s_stop(self, tmp_path):
        fake = FakeGms([gms.GmsError("rl", status=429)] * 20)
        code = run(tmp_path, "--phase", "C", "--execute", "--max-calls", "100", generate=fake)
        assert code == 1
        assert len(fake.calls) == 9  # 3건 x (1 + 재시도 2)


def test_default_sleep_is_two_seconds():
    assert capture.build_parser().parse_args([]).sleep == 2.0

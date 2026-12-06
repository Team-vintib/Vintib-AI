"""채팅 에이전트 데이터 수집 스크립트(`scripts/capture_chat_agent_data.py`) 테스트(CH042 0단계).

**네트워크·실제 키에 닿지 않는다.** `generate`(= `gms.generate_content`)를 가짜 함수로 주입한다
(`AI/CLAUDE.md` 하드 룰).
"""

import csv
import json
import re
from collections import Counter

import pytest

from app.pricing import gms
from scripts import capture_chat_agent_data as cap
from scripts.capture_chat_agent_data import main

FAKE_KEY = "fake-key-do-not-leak-0123"

CARDS = [
    {
        "product_id": n,
        "origin": f"seed_product:{n}",
        "title": f"유니크제목{n}",
        "brand": "BRAND",
        "description": f"카드전용설명문{n}",
        "condition_grade": "A",
        "size_label": "M",
        "color": f"카드전용색상{n}",
        "material": "Cotton",
        "sale_type": "DIRECT_SALE",
        "price": 10000 * n,
        "category_major": "TOP",
        "category_leaf": "TSHIRT",
        "measurements": {"총장": 60 + n},
        "synthetic_measurements": True,
        "seed_sentence": f"SEED문장{n}, 상태등급 A. 가격은 {10000 * n}원입니다.",
    }
    for n in (1, 2, 3)
]

SAID_ABOUT = "condition"  # 가짜 응답의 발언 질문 about
_ASSIGNED_LINE = re.compile(r"^(\d+)\. slot=(\w+), style=(\w+)", re.MULTILINE)


def assignment_of(card_number: int) -> list[dict]:
    return cap.assign_questions(CARDS[card_number - 1])


def _gemini(text: str, finish: str = "STOP") -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}]}


def a_payload(assignment, *, utterance="소매 끝에 올이 나갔어요.", texts=None) -> dict:
    """배정을 그대로 따른 A 응답 본문. `texts`가 있으면 질문 문장으로 쓴다."""
    questions = []
    for i, item in enumerate(assignment):
        question = {
            "n": item["n"],
            "text": texts[i] if texts else f"질문{item['n']}",
            "slot": item["slot"],
            "style": item["style"],
        }
        if item["slot"] == "seller_said":
            question["about"] = SAID_ABOUT
        questions.append(question)
    return {"seller_utterance": utterance, "questions": questions}


class FakeGms:
    """프롬프트로 묶음을 알아보고 형식에 맞는 응답을 돌려준다. `script`가 있으면 그 순서가 우선."""

    def __init__(self, script=None, flip_c=()):
        self.calls: list[dict] = []
        self._script = list(script or [])
        self._counter = 0
        self.slot_by_text: dict[str, str] = {}
        self.flip_c = set(flip_c)  # C가 일부러 다른 항목으로 답할 질문 텍스트

    def a_response(self, assignment) -> dict:
        texts = []
        for item in assignment:
            self._counter += 1
            text = f"가짜질문{self._counter}"
            self.slot_by_text[text] = item["slot"]
            texts.append(text)
        return _gemini(json.dumps(a_payload(assignment, texts=texts), ensure_ascii=False))

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self._script:
            step = self._script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        prompt = kwargs["prompt"]
        if "[상품 카드]" in prompt:
            assignment = [
                {"n": int(n), "slot": slot, "style": style}
                for n, slot, style in _ASSIGNED_LINE.findall(prompt)
            ]
            return self.a_response(assignment)
        numbered = re.findall(r"^(\d+)\. (.+)$", prompt, flags=re.MULTILINE)
        if "[근거 1" in prompt:
            answers = [
                {"n": int(n), "answerable": True, "evidence": "근거", "answer": "답입니다."}
                for n, _ in numbered
            ]
            return _gemini(json.dumps({"answers": answers}))
        labels = []
        for n, text in numbered:
            slot = self.slot_by_text[text]
            if text in self.flip_c:
                slot = "color" if slot != "color" else "material"
            labels.append({"n": int(n), "slot": slot})
        return _gemini(json.dumps({"labels": labels}))


@pytest.fixture
def out_dir(tmp_path):
    (tmp_path / "inputs").mkdir()
    with (tmp_path / "inputs" / "chat_cards.jsonl").open("w", encoding="utf-8") as handle:
        for card in CARDS:
            handle.write(json.dumps(card, ensure_ascii=False) + "\n")
    return tmp_path


def run(out_dir, *args, generate=None, api_key=FAKE_KEY):
    return main(
        ["--out-dir", str(out_dir), "--sleep", "0", *args],
        generate=generate or FakeGms(),
        api_key=api_key,
        sleep=lambda _s: None,
    )


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class TestSlots:
    def test_eighteen_slots_five_intents(self):
        assert len(cap.SLOTS) == 18
        assert {cap.intent_of(s) for s in cap.SLOTS} == set(cap.INTENTS)
        assert cap.intent_of("measurement") == "SPEC"
        assert cap.intent_of("current_bid") == "PRICE_AUCTION"
        assert cap.intent_of("refund") == "POLICY"
        assert cap.intent_of("seller_said") == "SELLER_SAID"
        assert cap.intent_of("seller_personal") == "OTHER"
        assert cap.STYLES == ("standard", "abbrev", "typo", "chosung")

    def test_negotiation_is_price_and_distinct_from_buy_now(self):
        assert cap.intent_of("negotiation") == "PRICE_AUCTION"
        assert "negotiation" in cap.SLOTS["buy_now_price"][1]
        assert "buy_now_price" in cap.SLOTS["negotiation"][1]

    def test_about_allows_only_spec_slots(self):
        assert set(cap.SPEC_SLOTS) == {s for s in cap.SLOTS if cap.intent_of(s) == "SPEC"}
        assert len(cap.SPEC_SLOTS) == 6


class TestPlan:
    def test_default_is_plan_only_with_zero_calls(self, out_dir, capsys):
        fake = FakeGms()
        assert run(out_dir, generate=fake) == 0
        out = capsys.readouterr().out
        assert fake.calls == []
        assert sorted(p.name for p in out_dir.iterdir()) == ["inputs"]  # 출력 파일을 안 만든다
        assert "GMS 호출 0건" in out
        assert "gemini-3.5-flash" in out
        assert "A         3         0         3" in out
        assert "B         0         0         0" in out
        assert "C         0         0         0" in out
        assert "A 기록이 없으면 0건" in out

    def test_missing_cards_file_errors(self, tmp_path):
        with pytest.raises(SystemExit):
            run(tmp_path)

    def test_phase_order_is_fixed(self):
        assert cap.parse_phases("C,A") == ["A", "C"]
        with pytest.raises(Exception):
            cap.parse_phases("D")


class TestExecuteGuards:
    def test_execute_without_max_calls_errors(self, out_dir):
        fake = FakeGms()
        with pytest.raises(SystemExit):
            run(out_dir, "--execute", generate=fake)
        assert fake.calls == []

    def test_execute_with_empty_key_errors(self, out_dir):
        fake = FakeGms()
        with pytest.raises(SystemExit):
            run(out_dir, "--execute", "--max-calls", "5", generate=fake, api_key=" ")
        assert fake.calls == []

    def test_summary_and_execute_are_exclusive(self, out_dir):
        fake = FakeGms()
        with pytest.raises(SystemExit):
            run(out_dir, "--summary", "--execute", "--max-calls", "1", generate=fake)
        assert fake.calls == []


class TestExecute:
    def test_full_run_a_b_c(self, out_dir):
        fake = FakeGms()
        assert run(out_dir, "--execute", "--max-calls", "50", generate=fake) == 0
        # A 3건, B 3건, C: 질문 36개 -> 1건
        assert len(fake.calls) == 7
        assert all(c["use_search"] is False for c in fake.calls)
        assert all(c["max_output_tokens"] > 0 for c in fake.calls)
        assert all(c["model"] == "gemini-3.5-flash" for c in fake.calls)
        a = read(out_dir / "questions_raw.jsonl")
        assert [r["task_id"] for r in a] == ["seed_product:1", "seed_product:2", "seed_product:3"]
        assert all(r["ok"] and r["http_status"] == 200 and r["raw"] for r in a)
        assert a[0]["questions"][0]["id"] == "q:1:1"
        assert a[2]["questions"][11]["id"] == "q:3:12"
        b = read(out_dir / "teacher_raw.jsonl")
        assert len(b) == 3 and len(b[0]["answers"]) == 8  # SPEC 4 + SELLER 2 + OTHER 2
        log = read(out_dir / "run_log.jsonl")[-1]
        assert log["stop_reason"] == "completed"
        assert log["total_calls"] == 7

    def test_b_sends_only_spec_seller_other(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--phase", "A,B", "--execute", "--max-calls", "10", generate=fake)
        b = read(out_dir / "teacher_raw.jsonl")
        a = {r["task_id"]: r for r in read(out_dir / "questions_raw.jsonl")}
        for record in b:
            sent = {
                q["id"]
                for q in a[record["task_id"]]["questions"]
                if cap.intent_of(q["slot"]) in cap.TEACHER_INTENTS
            }
            assert set(record["answers"]) == sent
            assert len(sent) == 8  # SPEC 4 + SELLER 2 + OTHER 2
            assert record["question_ids"] == sorted(sent, key=cap._question_sort_key)

    def test_cap_across_phases(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--execute", "--max-calls", "4", generate=fake)
        assert len(fake.calls) == 4
        log = read(out_dir / "run_log.jsonl")[-1]
        assert log["stop_reason"] == "max_calls"
        assert log["per_phase"]["A"]["actual"] == 3
        assert log["per_phase"]["B"]["actual"] == 1
        assert log["per_phase"]["C"]["actual"] == 0

    def test_resume_skips_ok_and_retries_failed(self, out_dir):
        bad = _gemini("이건 JSON이 아니다")
        fake = FakeGms(script=[FakeGms().a_response(assignment_of(1)), bad])
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "2", generate=fake)
        recs = read(out_dir / "questions_raw.jsonl")
        assert [r["ok"] for r in recs] == [True, False]
        assert recs[1]["reason"] == "JSON 파싱 실패"

        again = FakeGms()
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "10", generate=again)
        # 1번 카드는 건너뛰고 실패했던 2번과 3번만 부른다
        assert len(again.calls) == 2
        assert "유니크제목1" not in again.calls[0]["prompt"]
        assert "유니크제목2" in again.calls[0]["prompt"]
        # 다 받은 뒤에는 0건
        none = FakeGms()
        run(out_dir, "--execute", "--max-calls", "50", generate=none)
        assert all("[상품 카드]" not in c["prompt"] for c in none.calls)

    def test_uses_script_timeout_not_attribute_setting(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "1", generate=fake)
        assert fake.calls[0]["timeout"] == cap.CALL_TIMEOUT_SECONDS == 120.0

    def test_three_consecutive_auth_errors_stop(self, out_dir):
        errors = [gms.GmsError("quota", status=429) for _ in range(3)]
        fake = FakeGms(script=errors)
        code = run(out_dir, "--execute", "--max-calls", "50", generate=fake)
        assert code == 1
        assert len(fake.calls) == 3
        assert read(out_dir / "run_log.jsonl")[-1]["stop_reason"] == "auth_quota_errors"
        assert [r["http_status"] for r in read(out_dir / "questions_raw.jsonl")] == [429] * 3

    def test_success_resets_auth_counter(self, out_dir):
        extra = [dict(CARDS[0], product_id=n, origin=f"seed_product:{n}") for n in (4, 5)]
        with (out_dir / "inputs" / "chat_cards.jsonl").open("a", encoding="utf-8") as handle:
            for card in extra:
                handle.write(json.dumps(card, ensure_ascii=False) + "\n")
        err = gms.GmsError("x", status=401)
        fake = FakeGms(script=[err, err, FakeGms().a_response(assignment_of(3)), err, err])
        code = run(out_dir, "--phase", "A", "--execute", "--max-calls", "5", generate=fake)
        assert code == 0 and len(fake.calls) == 5  # 중간 성공이 연속 카운터를 0으로 되돌렸다
        assert read(out_dir / "run_log.jsonl")[-1]["stop_reason"] == "completed"

    def test_key_never_written(self, out_dir):
        run(out_dir, "--execute", "--max-calls", "50")
        run(out_dir, "--summary")
        for path in out_dir.rglob("*"):
            if path.is_file():
                assert FAKE_KEY not in path.read_text(encoding="utf-8")


class TestAssignment:
    def test_twelve_items_fixed_composition(self):
        for card in CARDS:
            items = cap.assign_questions(card)
            assert [i["n"] for i in items] == list(range(1, 13))
            intents = Counter(cap.intent_of(i["slot"]) for i in items)
            assert intents == {
                "SPEC": 4,
                "PRICE_AUCTION": 2,
                "POLICY": 2,
                "SELLER_SAID": 2,
                "OTHER": 2,
            }
            assert Counter(i["style"] for i in items) == {s: 3 for s in cap.STYLES}
            spec = [i for i in items if cap.intent_of(i["slot"]) == "SPEC"]
            assert [i["in_card"] for i in spec] == [True, True, True, False]
            said = [i for i in items if i["slot"] == "seller_said"]
            assert [i["mention"] for i in said] == [True, False]
            others = [i for i in items if i not in spec and i not in said]
            assert all(i["in_card"] is None and i["mention"] is None for i in others)

    def test_deterministic(self):
        assert cap.assign_questions(CARDS[0]) == cap.assign_questions(dict(CARDS[0]))

    def test_in_card_slots_have_values(self):
        card = dict(CARDS[0], measurements=None, color=None, brand=None, product_id=11)
        in_card = {i["slot"] for i in cap.assign_questions(card) if i["in_card"]}
        assert in_card <= {"size_label", "material", "condition"}

    def test_fewer_than_three_values_repeat(self):
        card = dict(CARDS[0], measurements=None, color=None, brand=None, material=None)
        in_card = [i["slot"] for i in cap.assign_questions(card) if i["in_card"]]
        assert len(in_card) == 3 and set(in_card) <= {"size_label", "condition"}

    def test_price_fixed_vs_auction(self):
        fixed = {
            i["slot"]
            for i in cap.assign_questions(CARDS[0])
            if i["slot"] in cap.SLOTS and cap.intent_of(i["slot"]) == "PRICE_AUCTION"
        }
        assert fixed == set(cap.PRICE_FIXED_SLOTS)
        seen = set()
        for pid in range(1, 21):
            card = dict(CARDS[0], product_id=pid, price=None, sale_type="AUCTION")
            pair = [
                i["slot"]
                for i in cap.assign_questions(card)
                if cap.intent_of(i["slot"]) == "PRICE_AUCTION"
            ]
            assert len(set(pair)) == 2 and set(pair) <= set(cap.PRICE_AUCTION_CHOICES)
            seen.update(pair)
        assert seen == set(cap.PRICE_AUCTION_CHOICES)

    def test_rotation_covers_slots(self):
        seen = Counter()
        for pid in range(1, 19):
            card = dict(CARDS[0], product_id=pid, brand="B")
            seen.update(i["slot"] for i in cap.assign_questions(card))
        for slot in (*cap.SPEC_SLOTS, *cap.POLICY_CHOICES, *cap.OTHER_CHOICES):
            assert seen[slot] > 0, slot

    def test_prompt_lists_assignment_and_confirmed_rules(self):
        items = assignment_of(1)
        prompt = cap.build_prompt_a(CARDS[0], items)
        for item in items:
            assert f"{item['n']}. slot={item['slot']}, style={item['style']}" in prompt
        assert "카드에 없는 값을 묻는다" in prompt and "언급하지 않고" in prompt
        assert "그대로 쓰거나 단어만 바꿔 쓰지 않는다" in prompt
        assert '"영업시간이 어떻게 되나요?"' in prompt and "[문장 규칙]" in prompt
        assert "이거 걍 M사이즈임?" not in prompt  # 옛 예시는 없다
        said = [line for line in prompt.splitlines() if "slot=seller_said" in line]
        assert len(said) == 2 and all(line.endswith("about 필수") for line in said)
        assert prompt.count('"slot": "seller_said"') == 2  # 출력 예시도 발언 질문 둘 다 about
        assert "세탁·드라이클리닝 이야기는 넣지 않는다" in prompt


class TestParseA:
    ASSIGNMENT = cap.assign_questions(dict(CARDS[0], product_id=7))
    META = {"product_id": 7, "assignment": ASSIGNMENT}

    def _payload(self, **kwargs):
        return a_payload(self.ASSIGNMENT, **kwargs)

    def parse(self, payload, fence=False):
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        if fence:
            text = f"```json\n{text}\n```"
        return cap.parse_response_a(text, self.META)

    def _index(self, slot):
        return next(i for i, item in enumerate(self.ASSIGNMENT) if item["slot"] == slot)

    def test_valid_records_assignment(self):
        parsed = self.parse(self._payload())
        assert parsed.ok and parsed.warnings == []
        questions = parsed.fields["questions"]
        assert questions[0]["id"] == "q:7:1"
        for q, item in zip(questions, self.ASSIGNMENT, strict=True):
            assert (q["slot"], q["style"], q["in_card"], q["mention"]) == (
                item["slot"],
                item["style"],
                item["in_card"],
                item["mention"],
            )

    def test_code_fence_ok(self):
        assert self.parse(self._payload(), fence=True).ok

    def test_bad_json(self):
        assert self.parse("{깨진").reason == "JSON 파싱 실패"

    def test_slot_mismatch_is_failure(self):
        payload = self._payload()
        payload["questions"][0]["slot"] = (
            "refund" if payload["questions"][0]["slot"] != "refund" else "color"
        )
        parsed = self.parse(payload)
        assert not parsed.ok and "1번 slot" in parsed.reason and "배정" in parsed.reason

    def test_style_mismatch_is_warning(self):
        payload = self._payload()
        assigned = payload["questions"][2]["style"]
        payload["questions"][2]["style"] = next(s for s in cap.STYLES if s != assigned)
        parsed = self.parse(payload)
        assert parsed.ok and len(parsed.warnings) == 1 and "3번 style" in parsed.warnings[0]
        assert parsed.fields["questions"][2]["style"] == assigned  # 기록은 배정 값

    def test_number_mismatch_is_failure(self):
        payload = self._payload()
        payload["questions"] = payload["questions"][:11]
        assert "번호 불일치" in self.parse(payload).reason
        payload = self._payload()
        payload["questions"][11]["n"] = 1
        assert not self.parse(payload).ok

    def test_order_in_response_does_not_matter(self):
        payload = self._payload()
        payload["questions"].reverse()
        parsed = self.parse(payload)
        assert parsed.ok and parsed.fields["questions"][0]["id"] == "q:7:1"

    def test_seller_said_about_kept_and_others_none(self):
        questions = self.parse(self._payload()).fields["questions"]
        assert [q["about"] for q in questions if q["slot"] == "seller_said"] == [SAID_ABOUT] * 2
        assert all(q["about"] is None for q in questions if q["slot"] != "seller_said")

    def test_seller_said_without_about_fails(self):
        payload = self._payload()
        del payload["questions"][self._index("seller_said")]["about"]
        parsed = self.parse(payload)
        assert not parsed.ok and "about" in parsed.reason

    @pytest.mark.parametrize("bad", ["shipping", "seller_said", "", None, "없는항목"])
    def test_seller_said_about_must_be_spec(self, bad):
        payload = self._payload()
        index = self._index("seller_said")
        payload["questions"][index]["about"] = bad
        parsed = self.parse(payload)
        assert not parsed.ok and f"{index + 1}번 발언 질문의 about" in parsed.reason

    def test_about_on_other_slots_is_ignored(self):
        payload = self._payload()
        payload["questions"][0]["about"] = "shipping"
        parsed = self.parse(payload)
        assert parsed.ok and parsed.fields["questions"][0]["about"] is None

    def test_empty_text_and_utterance(self):
        assert not self.parse(self._payload(utterance="  ")).ok
        payload = self._payload()
        payload["questions"][3]["text"] = " "
        assert not self.parse(payload).ok

    def test_max_tokens_is_failure(self, out_dir):
        body = FakeGms().a_response(assignment_of(1))["candidates"][0]["content"]["parts"][0]
        truncated = _gemini(body["text"], finish="MAX_TOKENS")
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "1", generate=FakeGms([truncated]))
        record = read(out_dir / "questions_raw.jsonl")[0]
        assert record["ok"] is False and "MAX_TOKENS" in record["reason"]
        assert "questions" not in record and record["raw"]

    def test_style_warning_recorded_on_record(self, out_dir):
        payload = a_payload(assignment_of(1))
        assigned = payload["questions"][0]["style"]
        payload["questions"][0]["style"] = next(s for s in cap.STYLES if s != assigned)
        response = _gemini(json.dumps(payload, ensure_ascii=False))
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "1", generate=FakeGms([response]))
        record = read(out_dir / "questions_raw.jsonl")[0]
        assert record["ok"] and record["warnings"]


class TestParseBC:
    def test_b_number_mismatch_is_failure(self):
        meta = {"question_ids": ["q:1:1", "q:1:2"]}
        text = json.dumps(
            {
                "answers": [
                    {"n": 1, "answerable": False, "evidence": None, "answer": None},
                    {"n": 3, "answerable": False, "evidence": None, "answer": None},
                ]
            }
        )
        parsed = cap.parse_response_b(text, meta)
        assert not parsed.ok and "번호 불일치" in parsed.reason

    def test_b_duplicate_number_is_failure(self):
        meta = {"question_ids": ["q:1:1", "q:1:2"]}
        item = {"n": 1, "answerable": False, "evidence": None, "answer": None}
        assert not cap.parse_response_b(json.dumps({"answers": [item, item]}), meta).ok

    def test_b_answerable_requires_evidence_and_answer(self):
        meta = {"question_ids": ["q:1:1"]}
        text = json.dumps(
            {"answers": [{"n": 1, "answerable": True, "evidence": "", "answer": "답"}]}
        )
        assert not cap.parse_response_b(text, meta).ok

    def test_b_unanswerable_nulls_out(self):
        meta = {"question_ids": ["q:1:1"]}
        text = json.dumps(
            {"answers": [{"n": 1, "answerable": False, "evidence": "x", "answer": "y"}]}
        )
        parsed = cap.parse_response_b(text, meta)
        assert parsed.ok
        assert parsed.fields["answers"]["q:1:1"] == {
            "n": 1,
            "answerable": False,
            "evidence": None,
            "answer": None,
        }

    def test_c_mismatch_and_bad_slot(self):
        meta = {"question_ids": ["q:1:1", "q:1:2"]}
        short = json.dumps({"labels": [{"n": 1, "slot": "color"}]})
        assert not cap.parse_response_c(short, meta).ok
        bad = json.dumps({"labels": [{"n": 1, "slot": "color"}, {"n": 2, "slot": "zzz"}]})
        assert not cap.parse_response_c(bad, meta).ok
        good = json.dumps({"labels": [{"n": 2, "slot": "color"}, {"n": 1, "slot": "refund"}]})
        assert cap.parse_response_c(good, meta).fields["labels"] == {
            "q:1:1": "refund",
            "q:1:2": "color",
        }


class TestPrompts:
    def test_a_prompt_has_card_and_requirements(self):
        prompt = cap.build_prompt_a(CARDS[0], assignment_of(1))
        assert "카드전용설명문1" in prompt and "카드전용색상1" in prompt
        assert "SEED문장1" not in prompt  # seed 문장은 카드의 내부 필드
        for slot in cap.SLOTS:
            assert slot in prompt
        assert "in_card" not in prompt and "JSON만 출력" in prompt  # in_card는 배정 값
        assert '"about"' in prompt and "언급하지 않고" in prompt and "아까" in prompt
        for slot in cap.SPEC_SLOTS:
            assert slot in prompt

    def test_b_prompt_has_seed_not_card_only_fields(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--phase", "A,B", "--execute", "--max-calls", "10", generate=fake)
        b_calls = [c for c in fake.calls if "[근거 1" in c["prompt"]]
        assert len(b_calls) == 3
        for n, call in enumerate(b_calls, start=1):
            assert f"SEED문장{n}" in call["prompt"]
            assert "소매 끝에 올이 나갔어요." in call["prompt"]
            assert f"카드전용설명문{n}" not in call["prompt"]
            assert f"카드전용색상{n}" not in call["prompt"]
            assert f"유니크제목{n}" not in call["prompt"].replace(f"SEED문장{n}", "")
            # 가격·정책 질문은 보내지 않는다 — 8개만 번호가 붙는다
            assert len(re.findall(r"^\d+\. ", call["prompt"], flags=re.MULTILINE)) == 8

    def test_c_prompt_has_no_labels_or_titles(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--execute", "--max-calls", "20", generate=fake)
        c_call = next(c for c in fake.calls if "[시청자 말]" in c["prompt"])
        prompt = c_call["prompt"]
        assert "유니크제목" not in prompt and "카드전용" not in prompt
        assert "in_card" not in prompt and "seller_utterance" not in prompt
        numbered = re.findall(r"^\d+\. (.+)$", prompt, flags=re.MULTILINE)
        assert len(numbered) == 36
        # 질문 줄에는 번호와 문장뿐이다 — A의 라벨(slot id)이 붙지 않는다
        assert all(re.fullmatch(r"가짜질문\d+", line) for line in numbered)


def _seed_a(out_dir, n_cards=3):
    """A 기록을 직접 써서 B·C 입력을 만든다(호출 없이)."""
    fake = FakeGms()
    run(out_dir, "--phase", "A", "--execute", "--max-calls", str(n_cards), generate=fake)
    return fake


class TestChunking:
    def test_deterministic_regardless_of_file_order(self, out_dir):
        _seed_a(out_dir)
        first = cap.build_tasks_c(out_dir)
        path = out_dir / "questions_raw.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join(reversed(lines)) + "\n", encoding="utf-8")
        second = cap.build_tasks_c(out_dir)
        assert [t.task_id for t in first] == [t.task_id for t in second]
        assert [t.meta["question_ids"] for t in first] == [t.meta["question_ids"] for t in second]
        assert [t.prompt for t in first] == [t.prompt for t in second]

    def test_chunks_of_forty(self, out_dir):
        _seed_a(out_dir)
        # 질문 36개 -> 1묶음. 카드를 늘려 40 넘기기
        cards = out_dir / "inputs" / "chat_cards.jsonl"
        extra = [dict(CARDS[0], product_id=n, origin=f"seed_product:{n}") for n in range(4, 8)]
        with cards.open("a", encoding="utf-8") as handle:
            for card in extra:
                handle.write(json.dumps(card, ensure_ascii=False) + "\n")
        _seed_a(out_dir, n_cards=4)
        tasks = cap.build_tasks_c(out_dir)
        sizes = [len(t.meta["question_ids"]) for t in tasks]
        assert sum(sizes) == 84 and sizes == [40, 40, 4]

    def test_covers_only_unlabeled_questions(self, out_dir):
        fake = _seed_a(out_dir)
        tasks = cap.build_tasks_c(out_dir)
        first_ids = tasks[0].meta["question_ids"]
        # 앞의 10개만 라벨이 이미 있다고 기록
        done = {
            "phase": "C",
            "task_id": "c:old",
            "ok": True,
            "labels": {qid: "color" for qid in first_ids[:10]},
            "question_ids": first_ids[:10],
        }
        cap.append_jsonl(out_dir / "relabel_raw.jsonl", done)
        remaining = cap.build_tasks_c(out_dir)
        ids = [qid for t in remaining for qid in t.meta["question_ids"]]
        assert len(ids) == 26 and not set(ids) & set(first_ids[:10])
        assert fake.calls  # (A 호출만 있었다)

    def test_task_id_stable_across_runs(self, out_dir):
        _seed_a(out_dir)
        assert cap.build_tasks_c(out_dir)[0].task_id == cap.build_tasks_c(out_dir)[0].task_id
        assert cap.chunk_task_id(["q:1:2", "q:1:1"]) == cap.chunk_task_id(["q:1:1", "q:1:2"])

    def test_c_resume_skips_labeled(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--execute", "--max-calls", "50", generate=fake)
        again = FakeGms()
        run(out_dir, "--execute", "--max-calls", "50", generate=again)
        assert again.calls == []


class TestSummary:
    def _prepare(self, out_dir):
        fake = FakeGms()
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "3", generate=fake)
        questions = read(out_dir / "questions_raw.jsonl")[0]["questions"]
        flip = {questions[0]["text"], questions[4]["text"]}  # 1번 카드의 2개를 C가 다르게 라벨
        fake.flip_c = flip
        run(out_dir, "--phase", "B,C", "--execute", "--max-calls", "20", generate=fake)
        return flip

    def test_numbers_and_csv(self, out_dir, capsys):
        flip = self._prepare(out_dir)
        capsys.readouterr()
        assert run(out_dir, "--summary") == 0
        out = capsys.readouterr().out
        assert "A 성공 질문 36개" in out
        assert "SPEC 12" in out and "PRICE_AUCTION 6" in out and "SELLER_SAID 6" in out
        assert "A-C 일치율(항목 기준): 34/36 (94.4%)" in out
        assert "B 답 가능 비율: 24/24 (100.0%)" in out
        assert (
            "in_card=false&답 가능 3건" in out
        )  # 가짜 B는 전부 true라 카드에 없는 값 3개가 불일치
        assert "A: 0건 / 0건" in out
        assert "발언 질문 about별(6개): condition 6" in out
        assert "말투 불일치 경고: 0건" in out
        assert "반복 문장(정규화 기준): 고유 36 / 전체 36, 반복 비율 0/36 (0.0%)" in out
        assert "발언 질문의 C 라벨: seller_said 6/6 (100.0%), about과 같음 0/6 (0.0%)" in out

        rows = list(csv.DictReader((out_dir / "review_sample.csv").open(encoding="utf-8-sig")))
        assert len(rows) == 36 and len(rows) <= cap.REVIEW_SAMPLE_SIZE  # 질문이 50 미만이면 전부
        assert list(rows[0]) == list(cap.REVIEW_COLUMNS)
        assert {r["text"] for r in rows[:2]} == flip  # 불일치가 맨 앞
        assert all(r["human_ok"] == "" for r in rows)

    def test_review_sample_capped_and_disagreements_first(self, out_dir):
        fake = FakeGms()
        extra = [dict(CARDS[0], product_id=n, origin=f"seed_product:{n}") for n in range(4, 8)]
        with (out_dir / "inputs" / "chat_cards.jsonl").open("a", encoding="utf-8") as handle:
            for card in extra:
                handle.write(json.dumps(card, ensure_ascii=False) + "\n")
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "7", generate=fake)
        texts = [q["text"] for r in read(out_dir / "questions_raw.jsonl") for q in r["questions"]]
        fake.flip_c = {texts[5], texts[40]}
        run(out_dir, "--phase", "C", "--execute", "--max-calls", "5", generate=fake)
        run(out_dir, "--summary")
        rows = list(csv.DictReader((out_dir / "review_sample.csv").open(encoding="utf-8-sig")))
        assert len(rows) == cap.REVIEW_SAMPLE_SIZE
        assert {r["text"] for r in rows[:2]} == {texts[5], texts[40]}
        assert all(r["a_slot"] != r["c_slot"] for r in rows[:2])
        assert len({r["question_id"] for r in rows}) == 50
        # 나머지는 여러 유형에 걸쳐 채운다
        intents = {cap.intent_of(r["a_slot"]) for r in rows[2:]}
        assert intents == set(cap.INTENTS)
        # 같은 입력이면 같은 표본
        first = [r["question_id"] for r in rows]
        run(out_dir, "--summary")
        again = list(csv.DictReader((out_dir / "review_sample.csv").open(encoding="utf-8-sig")))
        assert [r["question_id"] for r in again] == first

    def test_failure_counts(self, out_dir, capsys):
        fake = FakeGms(script=[_gemini("쓰레기"), FakeGms().a_response(assignment_of(2))])
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "2", generate=fake)
        capsys.readouterr()
        run(out_dir, "--summary")
        out = capsys.readouterr().out
        assert "A: 1건 / 1건" in out  # 실패 기록 1건, 아직 못 받은 task 1건

    def test_repeated_sentences_counted_after_normalization(self, out_dir, capsys):
        texts = ["ㅂㅍ 되나요?", "ㅂㅍ되나요", "ㅂㅍ 되나요 ?!"] + [
            f"서로다른{i}" for i in range(9)
        ]
        response = _gemini(json.dumps(a_payload(assignment_of(1), texts=texts), ensure_ascii=False))
        run(out_dir, "--phase", "A", "--execute", "--max-calls", "1", generate=FakeGms([response]))
        capsys.readouterr()
        run(out_dir, "--summary")
        out = capsys.readouterr().out
        assert "고유 10 / 전체 12, 반복 비율 2/12 (16.7%)" in out
        assert "'ㅂㅍ되나요' 3회" in out

    def test_normalize_text(self):
        assert cap.normalize_text(" ABC 되나요?! 🦊") == "abc되나요"

    def test_empty_summary_writes_no_csv(self, out_dir, capsys):
        assert run(out_dir, "--summary") == 0
        assert not (out_dir / "review_sample.csv").exists()
        assert "표본 CSV는 쓰지 않았다" in capsys.readouterr().out

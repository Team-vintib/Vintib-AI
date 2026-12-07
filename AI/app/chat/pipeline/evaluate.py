"""라이브 댓글 관리 정확도 평가 러너 (S15P11A108-196).

사용 예:
    python -m app.chat.pipeline.evaluate                # 전체(A/B/C/D) + 리포트 기록
    python -m app.chat.pipeline.evaluate --sets A       # 호환셋만
    python -m app.chat.pipeline.evaluate --sets ABD --concurrency 8   # 판정 + 동시 8건 지연
    python -m app.chat.pipeline.evaluate --classifier rule_based      # 운영 구성 대신 규칙 기반
    python -m app.chat.pipeline.evaluate --no-report    # 콘솔만
    python -m app.chat.pipeline.evaluate --sets E --no-report   # 채팅 에이전트 1층(CH042)만

분류기는 기본으로 운영 구성(`registry.ACTIVE_CLASSIFIER`, 모델이면 사전과 묶은 하이브리드)을
쓴다. 모델 백엔드는 처음 실행할 때 HuggingFace에서 모델을 내려받는다(과금 없음).

콘솔 표와 `artifacts/eval_report.md`를 만든다. 리포트는 생성물이라 gitignore 대상이다.
사람이 읽는 결론·정리는 계획서(`.claude/plans/ai/004-*.md`)의 "측정 결과" 절에 커밋한다.

**이 러너는 채택/반려 결론을 내지 않는다.** 수치와 실패 사례만 모아 보여 준다.

설계: .claude/plans/ai/004-live-comment-moderation-evaluation.md
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from app.chat import agent, agent_eval, registry
from app.chat.classifier import build_classifier
from app.chat.eval_dataset import (
    build_set_a,
    build_set_b,
    build_set_c,
    build_set_d,
    label_distribution,
)
from app.chat.eval_dataset import NORMAL as _NORMAL
from app.chat.evaluation import (
    FaqEval,
    ModerationEval,
    evaluate_faq,
    evaluate_moderation,
    measure_concurrent_latency,
)
from app.chat.faq import build_retriever

_DEFAULT_OUT = Path(__file__).resolve().parent.parent / "artifacts"
_REPORT_FILE = "eval_report.md"

# 모델 선정 단계 실측치 — `test/model_selection/classifier_benchmark.ipynb` §5 기록값.
# **이번에 재측정한 값이 아니다**(torch 미설치). Set A와 같은 210건 기준이라 대조만 한다.
_DOCUMENTED_BASELINES = (
    ("kor_unsmile (기존 baseline)", 0.833, 0.583, "문서 인용"),
    ("kcelectra_base_hate (1순위 후보)", 0.995, 0.988, "문서 인용"),
)


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _moderation_lines(
    result: ModerationEval, *, comparable: bool, classifier_key: str
) -> list[str]:
    """비매너 판정 결과를 표·사례 목록으로 렌더링한다."""
    stats = result.latency_stats()
    lines = [
        f"### 비매너 판정 — {result.name}",
        "",
        f"- 표본 {result.total}건 (혼동행렬: TP {result.true_positive} / "
        f"FP {result.false_positive} / FN {result.false_negative} / TN {result.true_negative})",
        f"- accuracy {_fmt_pct(result.accuracy)}",
        f"- 악성 precision {_fmt_pct(result.abuse_precision)} · "
        f"recall {_fmt_pct(result.abuse_recall)} · F1 {_fmt_pct(result.abuse_f1)}",
        f"- 정상 recall {_fmt_pct(result.normal_recall)} (= 1 − 오탐률)",
        f"- 지연 mean {stats.get('mean', 0):.2f}ms · p95 {stats.get('p95', 0):.2f}ms · "
        f"p99 {stats.get('p99', 0):.2f}ms (설계 목표 p95 300ms)",
        "",
    ]

    variants = result.variant_recall()
    if variants:
        lines += ["| 우회 변형 | 잡은 수 / 전체 | recall |", "| --- | --- | --- |"]
        lines += [
            f"| {variant} | {caught}/{total} | {_fmt_pct(caught / total if total else 0)} |"
            for variant, (caught, total) in variants.items()
        ]
        lines.append("")

    if comparable:
        lines += [
            "동일 210건 기준 모델 선정 단계 수치와의 대조 "
            "(**모델 수치는 문서 인용값이며 이번에 재측정한 것이 아니다**):",
            "",
            "| 분류기 | accuracy | 악성 recall | 출처 |",
            "| --- | --- | --- | --- |",
            f"| {classifier_key} (이번 실행) | {_fmt_pct(result.accuracy)} | "
            f"{_fmt_pct(result.abuse_recall)} | 이번 실측 |",
        ]
        lines += [
            f"| {name} | {_fmt_pct(acc)} | {_fmt_pct(recall)} | {source} |"
            for name, acc, recall, source in _DOCUMENTED_BASELINES
        ]
        lines.append("")

    lines += _case_lines("오탐 (정상 → 악성)", result.false_positives, show_rule=True)
    lines += _case_lines("미탐 (악성 → 정상)", result.false_negatives, show_rule=False)
    return lines


def _case_lines(title: str, cases: list, *, show_rule: bool) -> list[str]:
    if not cases:
        return [f"**{title}**: 없음", ""]
    header = "| 문장 | 매칭 어휘 |" if show_rule else "| 문장 | 변형 |"
    lines = [f"**{title}** — {len(cases)}건", "", header, "| --- | --- |"]
    for case in cases:
        detail = case.rule_label if show_rule else case.variant
        lines.append(f"| {case.comment} | {detail} |")
    lines.append("")
    return lines


def _faq_lines(result: FaqEval, cluster_threshold: float, grounding_threshold: float) -> list[str]:
    """반복질문 클러스터링·근거 결과를 렌더링한다."""
    metrics = result.clustering_metrics(cluster_threshold)
    lines = [
        "### 반복질문 — 클러스터링(B-2)",
        "",
        f"- 쌍 {len(result.pairs)}개 (같은 그룹 {sum(1 for p in result.pairs if p.same_group)}쌍)",
        f"- 임계치 {cluster_threshold}: precision {_fmt_pct(metrics['precision'])} · "
        f"recall {_fmt_pct(metrics['recall'])}",
        "",
        "| 임계치 | precision | recall |",
        "| --- | --- | --- |",
    ]
    lines += [
        f"| {point['threshold']:.2f} | {_fmt_pct(point['precision'])} | "
        f"{_fmt_pct(point['recall'])} |"
        for point in result.threshold_sweep()
    ]
    lines.append("")

    for label, pairs in (
        ("잘못 묶인 쌍 (다른 질문인데 클러스터링)", result.wrongly_clustered(cluster_threshold)),
        ("못 묶은 쌍 (같은 질문인데 분리)", result.wrongly_split(cluster_threshold)),
    ):
        if not pairs:
            lines += [f"**{label}**: 없음", ""]
            continue
        lines += [f"**{label}** — {len(pairs)}건", "", "| A | B | 유사도 |", "| --- | --- | --- |"]
        lines += [f"| {p.a} | {p.b} | {p.similarity:.4f} |" for p in pairs]
        lines.append("")

    lines += [
        "### 반복질문 — 근거 적절성(B-3)",
        "",
        f"- 그라운딩 임계치 {grounding_threshold}",
        f"- 지식베이스 내 {len(result.in_kb)}건: 근거 정확도 {_fmt_pct(result.doc_accuracy)} "
        f"(정답 {len(result.correct_doc_cases)} / 근거오답 {len(result.wrong_doc_cases)} / "
        f"침묵 {len(result.missed_answer_cases)})",
        f"- 지식베이스 밖 {len(result.out_of_kb)}건: 침묵 정확도 "
        f"{_fmt_pct(result.silence_accuracy)} (환각 {len(result.hallucinated_cases)}건)",
        "",
    ]
    if result.question_detection_misses:
        lines += [
            f"**B-1 질문 판별 실패** — {len(result.question_detection_misses)}건 "
            "(질문으로 인식되지 않아 반복질문 경로에 진입하지 못함)",
            "",
        ]
        lines += [f"- {q}" for q in result.question_detection_misses]
        lines.append("")

    for label, cases in (
        ("근거 있는데 침묵 (미탐)", result.missed_answer_cases),
        ("근거 문서 오답", result.wrong_doc_cases),
        ("근거 없는데 답변 (환각)", result.hallucinated_cases),
    ):
        if not cases:
            lines += [f"**{label}**: 없음", ""]
            continue
        lines += [
            f"**{label}** — {len(cases)}건",
            "",
            "| 질문 | 기대 문서 | top1 문서 | 유사도 |",
            "| --- | --- | --- | --- |",
        ]
        lines += [
            f"| {c.question} | {c.expected_doc_id or '(없음)'} | {c.top_doc_id} | "
            f"{c.top_score:.4f} |"
            for c in cases
        ]
        lines.append("")
    return lines


def run(
    sets: tuple[str, ...],
    *,
    classifier_key: str | None = None,
    concurrency: int = 0,
) -> list[str]:
    """선택한 세트를 평가하고 리포트 본문(마크다운 줄 목록)을 돌려준다."""
    embedder = registry.embedder_config()
    key = classifier_key or registry.ACTIVE_CLASSIFIER
    lines = [
        "# 라이브 댓글 관리 정확도 평가 리포트",
        "",
        f"평가 대상: `app/chat/` — 분류기 `{key}`, "
        f"임베더 `{registry.ACTIVE_EMBEDDER}`, retriever `{registry.ACTIVE_RETRIEVER}`",
        "",
        "> 이 리포트는 생성물이다. 결론·정리는 "
        "`.claude/plans/ai/004-live-comment-moderation-evaluation.md`에 기록한다.",
        "",
    ]

    classifier = build_classifier(key)

    if "A" in sets:
        cases = build_set_a()
        print(f"[evaluate] Set A 호환셋 {len(cases)}건 {label_distribution(cases)}")
        result = evaluate_moderation(cases, classifier, name="Set A 호환셋 (210건)")
        lines += _moderation_lines(result, comparable=True, classifier_key=key)
        _print_summary(result)

    if "B" in sets:
        cases = build_set_b()
        print(f"[evaluate] Set B 확장셋 {len(cases)}건 {label_distribution(cases)}")
        result = evaluate_moderation(cases, classifier, name="Set B 확장셋 (수제)")
        lines += _moderation_lines(result, comparable=False, classifier_key=key)
        _print_summary(result)

    if "D" in sets:
        cases = build_set_d()
        print(f"[evaluate] Set D 실측 사례셋 {len(cases)}건 {label_distribution(cases)}")
        result = evaluate_moderation(cases, classifier, name="Set D 실측 사례셋 (CH037)")
        lines += _moderation_lines(result, comparable=False, classifier_key=key)
        _print_summary(result)

    if concurrency > 0:
        lines += _concurrency_lines(classifier, concurrency)

    if "C" in sets:
        faq_cases = build_set_c()
        print(f"[evaluate] Set C 반복질문셋 {len(faq_cases)}건")
        faq_result = evaluate_faq(faq_cases, build_retriever())
        lines += _faq_lines(
            faq_result,
            embedder["cluster_similarity"],
            embedder["grounding_threshold"],
        )
        print(
            f"[evaluate]   근거 정확도 {_fmt_pct(faq_result.doc_accuracy)} · "
            f"침묵 정확도 {_fmt_pct(faq_result.silence_accuracy)} · "
            f"환각 {len(faq_result.hallucinated_cases)}건"
        )

    if "E" in sets:
        lines += _agent_lines()

    return lines


def _agent_lines() -> list[str]:
    """채팅 에이전트 1층(CH042)을 0단계 평가셋과 질문이 아닌 말로 잰다."""
    products = agent_eval.load_products()
    lines = ["### 채팅 에이전트 1층 (CH042) — Set E", ""]
    lines += [
        "| 묶음 | 질문 | 답변 | 오답률 | 답하면 안 되는 질문에 답함 | 응답률(항목 평균) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for split in agent_eval.SPLITS:
        result = agent_eval.evaluate(agent_eval.load_questions(split=split), products)
        print("[evaluate] " + agent_eval.format_report(f"Set E {split}", result))
        lines.append(
            f"| {split} | {result.total} | {result.answered} | "
            f"{result.wrong}/{result.answered} ({_fmt_pct(result.wrong_rate)}) | "
            f"{result.should_not_answered}/{result.should_not_total} "
            f"({_fmt_pct(result.should_not_rate)}) | {_fmt_pct(result.mean_response_rate)} |"
        )
    lines.append("")

    # 2단계: 경매 항목(가짜 경매 상태)과 가짜 여러 상품 방송(설계 2.8, 2.10).
    lines += ["| 묶음 | 경매 상태 | 경매 답 | 오답률 | 응답률 |", "| --- | --- | --- | --- | --- |"]
    for split in agent_eval.SPLITS:
        for status in ("READY", "RUNNING"):
            auction = agent_eval.evaluate_auction(
                agent_eval.load_questions(split=split), products, status
            )
            print("[evaluate] " + agent_eval.format_auction_report(f"Set E {split}", auction))
            lines.append(
                f"| {split} | {status} | {auction.answered} | "
                f"{auction.wrong}/{auction.answered} ({_fmt_pct(auction.wrong_rate)}) | "
                f"{auction.correct}/{auction.answerable} ({_fmt_pct(auction.response_rate)}) |"
            )
    lines.append("")
    # 하자(가짜 하자 요약, 사람이 붙인 하자 라벨, 설계 2.18.3).
    lines += ["| 묶음 | 하자 답 | 오답률 | 응답률 |", "| --- | --- | --- | --- |"]
    defect_labels = agent_eval.load_defect_labels()
    for split in agent_eval.SPLITS:
        defect = agent_eval.evaluate_defect(
            agent_eval.load_questions(split=split), products, defect_labels
        )
        print("[evaluate] " + agent_eval.format_defect_report(f"Set E {split}", defect))
        lines.append(
            f"| {split} | {defect.answered} | "
            f"{defect.wrong}/{defect.answered} ({_fmt_pct(defect.wrong_rate)}) | "
            f"{defect.correct}/{defect.labeled_true} ({_fmt_pct(defect.response_rate)}) |"
        )
    lines.append("")
    lines += [
        "| 여러 상품 방송 | 다른 상품 질문 | 카드 답 | 다른 상품 값으로 답함 |",
        "| --- | --- | --- | --- |",
    ]
    for require_name in (False, True):
        multi = agent_eval.evaluate_multi_product(
            agent_eval.load_questions(), products, require_name=require_name
        )
        name = "이름이 있을 때만" if require_name else "소개 중인 상품으로"
        print("[evaluate] " + agent_eval.format_multi_report(f"Set E {name}", multi))
        lines.append(
            f"| {name} | {multi.other_questions} | {multi.answered_other} | "
            f"{multi.wrong_product} ({_fmt_pct(multi.wrong_product_rate)}) |"
        )
    lines.append("")

    # 분포 밖: 질문이 아닌 정상 발화에 답이 나가면 안 된다.
    pid, product = next(iter(products.items()))
    card = agent_eval.product_card(pid, product)
    mock = json.loads((agent_eval.QUESTIONS_FILE.parent / "mock_comments.json").read_text("utf-8"))
    outside = {
        "mock_comments 전체": [row["content"] for row in mock],
        "Set A 정상": [c.comment for c in build_set_a() if c.expected == _NORMAL],
        "Set B 정상": [c.comment for c in build_set_b() if c.expected == _NORMAL],
        "Set D 정상": [c.comment for c in build_set_d() if c.expected == _NORMAL],
    }
    lines += ["| 질문이 아닌 말 | 문장 | 답이 나간 수 |", "| --- | --- | --- |"]
    for name, texts in outside.items():
        answered = agent_eval.evaluate_out_of_domain(texts, card)
        print(f"[evaluate]   분포 밖 {name}: {len(answered)}/{len(texts)}건에 답함")
        lines.append(f"| {name} | {len(texts)} | {len(answered)} |")
    lines.append("")

    # 판정 경로에 더해지는 시간: 항목 규칙 + 카드 조회 + 틀 문장(단건).
    texts = [q["text"] for q in agent_eval.load_questions()]
    cards = [card]
    elapsed = []
    for text in texts:
        started = time.perf_counter()
        agent.decide(text, cards)
        elapsed.append((time.perf_counter() - started) * 1000)
    elapsed.sort()
    p95 = elapsed[int(len(elapsed) * 0.95) - 1]
    print(f"[evaluate]   1층 단건 지연 p95 {p95:.3f}ms (문장 {len(texts)}개)")
    lines += [f"- 1층 단건 지연 p95 {p95:.3f}ms (문장 {len(texts)}개, 모델 없음)", ""]
    return lines


def _concurrency_lines(classifier, workers: int) -> list[str]:
    """Set A 문장을 `workers`개 스레드로 동시에 판정해 지연을 잰다(판정 API의 동시 요청 흉내)."""
    texts = [case.comment for case in build_set_a()]
    measured = measure_concurrent_latency(texts, classifier, workers=workers)
    stats = measured.stats()
    print(
        f"[evaluate] 동시 {workers}건 — p50 {stats['p50']:.1f}ms · p95 {stats['p95']:.1f}ms · "
        f"p99 {stats['p99']:.1f}ms · {measured.throughput:.1f}건/s"
    )
    return [
        f"### 동시 요청 지연 — 스레드 {workers}개",
        "",
        f"- Set A {measured.requests}건, 총 {measured.wall_seconds:.2f}초 "
        f"({measured.throughput:.1f}건/s)",
        f"- p50 {stats['p50']:.1f}ms · p95 {stats['p95']:.1f}ms · p99 {stats['p99']:.1f}ms "
        "(단건 설계 목표 p95 300ms, BE read-timeout 5초)",
        "",
    ]


def _print_summary(result: ModerationEval) -> None:
    stats = result.latency_stats()
    print(
        f"[evaluate]   accuracy {_fmt_pct(result.accuracy)} · "
        f"악성 P {_fmt_pct(result.abuse_precision)} / R {_fmt_pct(result.abuse_recall)} · "
        f"오탐 {result.false_positive}건 / 미탐 {result.false_negative}건 · "
        f"p95 {stats.get('p95', 0):.2f}ms"
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="라이브 댓글 관리 정확도 평가(오프라인).")
    parser.add_argument(
        "--sets",
        default="ABCD",
        help="평가할 세트 조합. A=호환셋 B=확장셋 C=반복질문셋 D=실측 사례셋 "
        "E=채팅 에이전트 1층 (기본 ABCD)",
    )
    parser.add_argument(
        "--classifier",
        default=None,
        help=f"분류기 백엔드 키 (기본: 운영 구성 {registry.ACTIVE_CLASSIFIER!r})",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=0,
        help="동시 요청 지연을 잴 스레드 수. 0이면 재지 않는다 (기본 0)",
    )
    parser.add_argument("--out", type=Path, default=_DEFAULT_OUT, help="리포트 출력 디렉터리")
    parser.add_argument("--no-report", action="store_true", help="파일로 쓰지 않고 콘솔만")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    sets = tuple(ch for ch in args.sets.upper() if ch in "ABCDE")
    if not sets:
        raise SystemExit("--sets 에 A/B/C/D/E 중 하나 이상을 지정하세요")

    lines = run(sets, classifier_key=args.classifier, concurrency=args.concurrency)

    if args.no_report:
        return
    args.out.mkdir(parents=True, exist_ok=True)
    report_path = args.out / _REPORT_FILE
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[evaluate] 리포트 기록 완료 → {report_path}")


if __name__ == "__main__":
    main()

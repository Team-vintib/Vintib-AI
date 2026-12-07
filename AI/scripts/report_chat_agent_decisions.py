"""채팅 에이전트 1층 판정 기록 집계(CH042 2.18.2).

RAG DB의 `chat_agent_decision`만 읽는다. GMS·외부 API를 부르지 않는다. 여러 상품 방송에서 "상품 이름 없이 다른
상품을 묻는 질문"이 얼마나 오는지 재서, 이름 요구 설정(`AGENT_MULTI_PRODUCT_REQUIRE_NAME`, 2.17)을 끌지 정한다.

세 단계로 쓴다(`AI/`에서):

    # 1. 요약: 항목별 답함·기권, 방송 크기별 응답률, 이름 없는 질문 비율, 전환 뒤 초 분포
    python scripts/report_chat_agent_decisions.py summary --since 2026-12-08

    # 2. 사람 확인용 표본 CSV(여러 상품 방송에서 이름 없이 온 카드 항목 질문, 최대 200개)
    python scripts/report_chat_agent_decisions.py sample --since 2026-12-08 --out review.csv

    # 3. `label` 열에 current / other / unknown을 붙인 CSV로 판단
    python scripts/report_chat_agent_decisions.py judge --labels review.csv

다른 상품을 묻는지는 문장만으로 정할 수 없어 사람이 본다. 표본의 앞뒤 질문은 판정 기록에 남은 질문(1층 항목이 잡힌
메시지)만이라 실제 채팅의 앞뒤 메시지와 다를 수 있다.

판단 기준(2.18.2, 승인 2026-12-07):

- 사람이 current / other로 붙인 표본이 50개 미만이면 판단하지 않는다.
- other 비율이 2% 이하면 이름 요구를 끄고 전환 대기는 0초.
- 아니어도 other의 80% 이상이 전환 뒤 60초 안에 왔으면 이름 요구를 끄고 전환 대기 60초.
- 둘 다 아니면 지금 설정을 유지한다.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.chat.agent_slots import CARD_SLOTS  # noqa: E402

MIN_LABELED = 50
MAX_OTHER_RATIO = 0.02
GRACE_SECONDS = 60.0
MIN_WITHIN_GRACE = 0.8
SAMPLE_SIZE = 200
BUCKET_SECONDS = 10
NEIGHBORS = 2

LABEL_CURRENT, LABEL_OTHER, LABEL_UNKNOWN = "current", "other", "unknown"

SAMPLE_COLUMNS = (
    "decision_id",
    "live_id",
    "message_id",
    "created_at",
    "content",
    "current_product",
    "products",
    "seconds_since_switch",
    "prev_2",
    "prev_1",
    "next_1",
    "next_2",
    "label",
)


# -- 읽기 -------------------------------------------------------------------------


def load_rows(
    since: datetime | None, until: datetime | None, live_ids: Sequence[int]
) -> list[dict]:
    """판정 기록을 시간순으로 읽는다."""
    from sqlalchemy import select

    from app.chat.decision_log import ChatAgentDecision
    from app.core.db import get_vector_engine

    query = select(ChatAgentDecision.__table__).order_by(
        ChatAgentDecision.live_id, ChatAgentDecision.created_at, ChatAgentDecision.id
    )
    if since is not None:
        query = query.where(ChatAgentDecision.created_at >= since)
    if until is not None:
        query = query.where(ChatAgentDecision.created_at < until)
    if live_ids:
        query = query.where(ChatAgentDecision.live_id.in_(live_ids))
    with get_vector_engine().connect() as conn:
        return [dict(row._mapping) for row in conn.execute(query)]


# -- 요약 -------------------------------------------------------------------------


def is_multi(row: Mapping[str, Any]) -> bool:
    return (row.get("product_count") or 0) > 1


def nameless_card_questions(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """여러 상품 방송에서 상품 이름 없이 온 카드 항목 질문."""
    return [
        r
        for r in rows
        if is_multi(r) and r["slot"] in CARD_SLOTS and r.get("named_product_id") is None
    ]


def switch_bucket(seconds: float | None) -> str:
    if seconds is None:
        return "모름"
    start = int(seconds // BUCKET_SECONDS) * BUCKET_SECONDS
    return f"{start}-{start + BUCKET_SECONDS}초"


def _bucket_key(label: str) -> tuple[int, int]:
    return (1, 0) if label == "모름" else (0, int(label.split("-")[0]))


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_slot: dict[str, Counter] = defaultdict(Counter)
    by_size: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        by_slot[r["slot"]][r["outcome"]] += 1
        by_size["여러 상품" if is_multi(r) else "상품 1건"][r["outcome"]] += 1
    multi_card = [r for r in rows if is_multi(r) and r["slot"] in CARD_SLOTS]
    nameless = nameless_card_questions(rows)
    buckets = Counter(switch_bucket(r.get("seconds_since_switch")) for r in nameless)
    return {
        "rows": len(rows),
        "lives": len({r["live_id"] for r in rows}),
        "by_slot": {slot: dict(c) for slot, c in sorted(by_slot.items())},
        "by_size": {size: dict(c) for size, c in sorted(by_size.items())},
        "multi_card_questions": len(multi_card),
        "nameless_card_questions": len(nameless),
        "switch_buckets": dict(sorted(buckets.items(), key=lambda kv: _bucket_key(kv[0]))),
    }


def format_summary(summary: Mapping[str, Any]) -> str:
    lines = [f"판정 {summary['rows']}건, 방송 {summary['lives']}개", "", "항목별 결과:"]
    for slot, counts in summary["by_slot"].items():
        lines.append(f"  {slot}: {_counts(counts)}")
    lines += ["", "방송 크기별:"]
    for size, counts in summary["by_size"].items():
        total = sum(counts.values())
        rate = counts.get("ANSWERED", 0) / total if total else 0.0
        lines.append(f"  {size}: {_counts(counts)} (응답률 {rate:.1%})")
    multi, nameless = summary["multi_card_questions"], summary["nameless_card_questions"]
    share = nameless / multi if multi else 0.0
    lines += [
        "",
        f"여러 상품 방송 카드 항목 질문 {multi}개 중 상품 이름 없음 {nameless}개 ({share:.1%})",
        "상품 전환 뒤 초(이름 없는 질문):",
    ]
    for bucket, count in summary["switch_buckets"].items():
        lines.append(f"  {bucket}: {count}")
    return "\n".join(lines)


def _counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))


# -- 표본 -------------------------------------------------------------------------


def _product_name(products: Mapping[str, str] | None, product_id: int | None) -> str:
    if product_id is None:
        return ""
    name = (products or {}).get(str(product_id))
    return f"{product_id}:{name}" if name else str(product_id)


def sample_for_review(
    rows: Sequence[Mapping[str, Any]], *, size: int = SAMPLE_SIZE, seed: int = 0
) -> list[dict[str, Any]]:
    """이름 없는 카드 항목 질문을 최대 `size`개 뽑아 사람 확인용 행으로 만든다. 앞뒤 질문 2개씩을 붙인다."""
    by_live: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by_live[r["live_id"]].append(r)
    position = {id(r): (r["live_id"], i) for lid, rs in by_live.items() for i, r in enumerate(rs)}

    candidates = nameless_card_questions(rows)
    picked = random.Random(seed).sample(candidates, min(size, len(candidates)))
    picked.sort(key=lambda r: (r["live_id"], position[id(r)][1]))

    out = []
    for r in picked:
        live_rows = by_live[r["live_id"]]
        i = position[id(r)][1]

        def neighbor(offset: int, live_rows=live_rows, i=i) -> str:
            j = i + offset
            return live_rows[j]["content"] if 0 <= j < len(live_rows) else ""

        products = r.get("products") or {}
        seconds = r.get("seconds_since_switch")
        out.append(
            {
                "decision_id": r.get("id"),
                "live_id": r["live_id"],
                "message_id": r.get("message_id"),
                "created_at": r.get("created_at"),
                "content": r["content"],
                "current_product": _product_name(products, r.get("current_product_id")),
                "products": " / ".join(f"{pid}:{title}" for pid, title in sorted(products.items())),
                "seconds_since_switch": "" if seconds is None else round(seconds, 1),
                "prev_2": neighbor(-2),
                "prev_1": neighbor(-1),
                "next_1": neighbor(1),
                "next_2": neighbor(2),
                "label": "",
            }
        )
    return out


def write_sample(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SAMPLE_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


# -- 판단 -------------------------------------------------------------------------


@dataclass(frozen=True)
class Judgement:
    labeled: int
    other: int
    other_ratio: float
    within_grace: float | None
    decision: str
    require_name: bool
    grace_seconds: float | None


def judge(rows: Iterable[Mapping[str, str]]) -> Judgement:
    """라벨을 붙인 표본으로 2.17 설정을 정한다(모듈 docstring의 기준)."""
    labeled = [
        r for r in rows if (r.get("label") or "").strip().lower() in (LABEL_CURRENT, LABEL_OTHER)
    ]
    other = [r for r in labeled if r["label"].strip().lower() == LABEL_OTHER]
    ratio = len(other) / len(labeled) if labeled else 0.0
    within = None
    if other:
        quick = [r for r in other if _seconds(r) is not None and _seconds(r) <= GRACE_SECONDS]
        within = len(quick) / len(other)

    if len(labeled) < MIN_LABELED:
        return Judgement(
            len(labeled), len(other), ratio, within, "표본 부족 — 더 모은다", True, None
        )
    if ratio <= MAX_OTHER_RATIO:
        return Judgement(
            len(labeled), len(other), ratio, within, "이름 요구 끄기, 전환 대기 0초", False, 0.0
        )
    if within is not None and within >= MIN_WITHIN_GRACE:
        return Judgement(
            len(labeled),
            len(other),
            ratio,
            within,
            f"이름 요구 끄기, 전환 대기 {GRACE_SECONDS:.0f}초",
            False,
            GRACE_SECONDS,
        )
    return Judgement(len(labeled), len(other), ratio, within, "지금 설정 유지", True, None)


def _seconds(row: Mapping[str, str]) -> float | None:
    value = (row.get("seconds_since_switch") or "").strip()
    return float(value) if value else None


def read_labels(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def format_judgement(result: Judgement) -> str:
    within = "-" if result.within_grace is None else f"{result.within_grace:.0%}"
    lines = [
        f"라벨 붙은 표본 {result.labeled}개(current/other), other {result.other}개 "
        f"({result.other_ratio:.1%})",
        f"other 중 전환 뒤 {GRACE_SECONDS:.0f}초 안: {within}",
        f"판단: {result.decision}",
    ]
    if not result.require_name:
        lines.append(
            "registry: AGENT_MULTI_PRODUCT_REQUIRE_NAME = False, "
            f"AGENT_PRODUCT_SWITCH_GRACE_SECONDS = {result.grace_seconds:.1f}"
        )
    return "\n".join(lines)


# -- CLI --------------------------------------------------------------------------


def _day(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value), time.min).astimezone()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("summary", "sample"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--since", type=_day, help="이 날짜(YYYY-MM-DD, 로컬) 이후")
        cmd.add_argument("--until", type=_day, help="이 날짜 전까지")
        cmd.add_argument("--live", type=int, action="append", default=[], help="방송 id(여러 번)")
    sub.choices["summary"].add_argument("--json", action="store_true", help="JSON으로 출력")
    sub.choices["sample"].add_argument("--out", type=Path, required=True)
    sub.choices["sample"].add_argument("--size", type=int, default=SAMPLE_SIZE)
    sub.choices["sample"].add_argument("--seed", type=int, default=0)
    judge_cmd = sub.add_parser("judge")
    judge_cmd.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "judge":
        print(format_judgement(judge(read_labels(args.labels))))
        return 0

    rows = load_rows(args.since, args.until, args.live)
    if args.command == "summary":
        summary = summarize(rows)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(format_summary(summary))
        return 0

    sample = sample_for_review(rows, size=args.size, seed=args.seed)
    write_sample(args.out, sample)
    print(f"{len(sample)}개를 {args.out}에 썼다. label 열에 current / other / unknown을 붙인다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

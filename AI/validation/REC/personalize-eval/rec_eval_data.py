"""개인화 추천 오프라인 평가 — 데이터 준비(임베딩 내보내기·합성 페르소나·실데이터 신호 읽기).

PoC 코드다(프로덕션 아님). 설계: `docs/plans/AI/CH038-rec-eval-cleanup.md` 2단계.

- `export_embeddings`: 로컬 `postgres-vector`의 전체 임베딩을 npz로 내보낸다. DB가 필요해서 사용자가
  직접 실행한다(이 모듈의 나머지 함수는 numpy만 쓴다).
- `build_personas`: 임베딩만으로 만드는 합성 페르소나. 카테고리 = 취향이라는 가정이라 절대값이 아니라
  설정 간 비교에만 쓴다.
- `load_real_personas`: `export_rec_signals.sql`이 만든 CSV를 읽는다.

실행:
    python rec_eval_data.py export --out artifacts/embeddings.npz
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

# `app.*`를 cwd와 무관하게 import하려고 AI 루트를 sys.path에 넣는다(AI/validation/REC/<폴더>/).
_AI_ROOT = Path(__file__).resolve().parents[3]
if str(_AI_ROOT) not in sys.path:
    sys.path.insert(0, str(_AI_ROOT))

from app.recommend.personalize.profile import Signal  # noqa: E402

# 합성 신호의 유형 분포. 운영 추정치이며 가정 상수다 — 리포트에 그대로 적는다.
TYPE_MIX: dict[str, float] = {"WISH": 0.5, "TRYON": 0.2, "BID": 0.2, "PURCHASE": 0.1}
MIN_CATEGORY_SIZE = 10
MIN_SIGNALS = 3
MAX_SIGNALS = 12
MAX_SIGNAL_AGE_DAYS = 90.0
# 카테고리 1개 페르소나의 비율. 나머지는 2개.
SINGLE_CATEGORY_PROB = 0.6


@dataclass(frozen=True)
class Catalog:
    """임베딩 전체. `vectors`는 L2 정규화된 float32[N, D], `categories`는 없으면 `""`."""

    ids: np.ndarray
    vectors: np.ndarray
    categories: np.ndarray
    index_of: dict[int, int]

    def __len__(self) -> int:
        return len(self.ids)

    def category_of(self, product_id: int) -> str:
        return str(self.categories[self.index_of[product_id]])


@dataclass(frozen=True)
class Persona:
    """평가 대상 회원 한 명. `signals`는 가린 신호를 뺀 나머지다."""

    key: str
    signals: list[Signal]
    heldout_product_id: int


@dataclass(frozen=True)
class RealLoadStats:
    """실데이터를 읽으며 버린 양. 리포트에 적는다."""

    members_total: int
    members_kept: int
    members_dropped_few_signals: int
    signals_total: int
    signals_dropped_no_embedding: int


def _normalize_rows(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return (vectors / norms).astype(np.float32)


def make_catalog(ids, vectors, categories) -> Catalog:
    ids_arr = np.asarray(ids, dtype=np.int64)
    return Catalog(
        ids=ids_arr,
        vectors=_normalize_rows(np.asarray(vectors, dtype=np.float32)),
        categories=np.asarray(categories, dtype=str),
        index_of={int(pid): i for i, pid in enumerate(ids_arr)},
    )


def export_embeddings(out_path: str | Path) -> int:
    """로컬 `postgres-vector`의 전체 임베딩을 npz로 쓴다. 쓴 행 수를 돌려준다.

    DB 접속(`app.core.db`)이 필요하므로 무거운 import는 함수 안에서 한다.
    """
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.core.db import get_vector_engine
    from app.recommend.personalize.embedding_store import ProductGarmentEmbedding as Row

    with Session(get_vector_engine()) as session:
        rows = session.execute(
            select(Row.product_id, Row.embedding, Row.category).order_by(Row.product_id)
        ).all()
    if not rows:
        raise SystemExit("product_garment_embedding에 행이 없다")
    catalog = make_catalog(
        [r.product_id for r in rows],
        [list(r.embedding) for r in rows],
        [r.category or "" for r in rows],
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out, ids=catalog.ids, vectors=catalog.vectors, categories=catalog.categories
    )
    return len(catalog)


def load_catalog(path: str | Path) -> Catalog:
    with np.load(path, allow_pickle=False) as data:
        return make_catalog(data["ids"], data["vectors"], data["categories"])


def split_last(signals: list[Signal]) -> tuple[list[Signal], Signal]:
    """시간순으로 마지막 신호 1건을 가린다. `(나머지, 가린 신호)`. 합성·실데이터가 같이 쓴다."""
    if not signals:
        raise ValueError("신호가 없다")
    ordered = sorted(signals, key=lambda s: (s.occurred_at, s.product_id))
    return ordered[:-1], ordered[-1]


def build_personas(catalog: Catalog, *, n: int = 300, seed: int, now: datetime) -> list[Persona]:
    """합성 페르소나 `n`명. 같은 `seed`면 항상 같다.

    상품이 `MIN_CATEGORY_SIZE`개 이상인 카테고리만 쓴다. 페르소나마다 카테고리 1개(60%) 또는 2개
    (40%)에서 상품을 비복원 추출해 신호 3~12건을 만들고, 시간순 마지막 1건을 정답으로 가린다.
    """
    by_category: dict[str, np.ndarray] = {}
    for category in sorted(set(catalog.categories.tolist()) - {""}):
        members = np.flatnonzero(catalog.categories == category)
        if len(members) >= MIN_CATEGORY_SIZE:
            by_category[category] = members
    if not by_category:
        raise ValueError(f"상품이 {MIN_CATEGORY_SIZE}개 이상인 카테고리가 없다")

    keys = list(by_category)
    types = list(TYPE_MIX)
    probs = np.asarray([TYPE_MIX[t] for t in types], dtype=np.float64)
    rng = np.random.default_rng(seed)
    personas: list[Persona] = []
    for i in range(n):
        n_categories = 1 if rng.random() < SINGLE_CATEGORY_PROB else 2
        chosen = rng.choice(len(keys), size=min(n_categories, len(keys)), replace=False)
        pool = np.concatenate([by_category[keys[c]] for c in chosen])
        count = min(int(rng.integers(MIN_SIGNALS, MAX_SIGNALS + 1)), len(pool))
        picked = rng.choice(pool, size=count, replace=False)
        kinds = rng.choice(len(types), size=count, p=probs)
        ages = rng.uniform(0.0, MAX_SIGNAL_AGE_DAYS, size=count)
        signals = [
            Signal(
                product_id=int(catalog.ids[idx]),
                type=types[int(kind)],
                occurred_at=now - timedelta(days=float(age)),
            )
            for idx, kind, age in zip(picked, kinds, ages, strict=True)
        ]
        visible, heldout = split_last(signals)
        personas.append(
            Persona(key=f"syn-{seed}-{i}", signals=visible, heldout_product_id=heldout.product_id)
        )
    return personas


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def read_signal_rows(csv_path: str | Path) -> dict[str, list[Signal]]:
    """`export_rec_signals.sql`의 CSV(member_hash, product_id, type, occurred_at)를 회원별로 읽는다."""
    grouped: dict[str, list[Signal]] = defaultdict(list)
    with open(csv_path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            grouped[row["member_hash"]].append(
                Signal(
                    product_id=int(row["product_id"]),
                    type=row["type"],
                    occurred_at=_parse_time(row["occurred_at"]),
                )
            )
    return grouped


def load_real_personas(
    csv_path: str | Path, catalog: Catalog
) -> tuple[list[Persona], RealLoadStats]:
    """실데이터 신호로 페르소나를 만든다.

    임베딩이 없는 신호 상품을 먼저 버리고, 남은 신호가 3건 미만인 회원을 버린다. 버린 수는 함께
    돌려줘 리포트에 적는다.
    """
    grouped = read_signal_rows(csv_path)
    personas: list[Persona] = []
    dropped_signals = 0
    dropped_members = 0
    total_signals = 0
    for member, signals in sorted(grouped.items()):
        total_signals += len(signals)
        usable = [s for s in signals if s.product_id in catalog.index_of]
        dropped_signals += len(signals) - len(usable)
        if len(usable) < MIN_SIGNALS:
            dropped_members += 1
            continue
        visible, heldout = split_last(usable)
        personas.append(
            Persona(
                key=f"real-{member[:8]}", signals=visible, heldout_product_id=heldout.product_id
            )
        )
    stats = RealLoadStats(
        members_total=len(grouped),
        members_kept=len(personas),
        members_dropped_few_signals=dropped_members,
        signals_total=total_signals,
        signals_dropped_no_embedding=dropped_signals,
    )
    return personas, stats


def max_occurred_at(csv_path: str | Path) -> datetime:
    rows = read_signal_rows(csv_path)
    return max(s.occurred_at for signals in rows.values() for s in signals)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="로컬 postgres-vector의 임베딩을 npz로 내보낸다")
    export.add_argument("--out", default="artifacts/embeddings.npz")
    args = parser.parse_args(argv)
    if args.command == "export":
        count = export_embeddings(args.out)
        print(f"{count}건 -> {args.out}")


if __name__ == "__main__":
    main()

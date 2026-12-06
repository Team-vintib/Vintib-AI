"""개인화 추천 오프라인 평가 — 대리 데이터(공개 데이터셋) 임베딩 만들기.

PoC 코드다(프로덕션 아님). 설계: `docs/plans/AI/CH038-rec-eval-cleanup.md` 2.8.

운영 임베딩을 구할 수 없을 때, DeepFashion In-shop(`Marqo/deepfashion-inshop`)을 운영과 같은 함수
(`worker/models/sam3/garment_embedding.embed_garment`)로 임베딩해 하네스가 읽는 npz를 만든다.

- 상품당 정면 사진 1장만 쓴다. 같은 상품의 다른 시점·다른 촬영 묶음은 거의 같은 벡터라 SimHit를 부풀린다.
- 카테고리 = 성별 + 의류 종류(예: `women_tees_tanks`, `men_denim`).
- 상품 id는 데이터셋 상품 id를 정렬한 순번(1부터)이고, 대응표를 CSV로 남긴다.

원본 데이터(parquet·이미지)는 HF 캐시에만 두고 저장소에 넣지 않는다. 출력은 `artifacts/`(gitignore)다.
torch·transformers·pyarrow·PIL은 함수 안에서 import한다 — 이 모듈을 import하는 테스트는 numpy만 쓴다.

실행(torch·transformers가 있는 환경):
    python rec_eval_proxy_data.py embed --out artifacts/embeddings_deepfashion.npz [--limit 50]
    python rec_eval_proxy_data.py sample --src artifacts/embeddings_deepfashion.npz \
        --out artifacts/embeddings_deepfashion_1000.npz --n 1000 --seed 0
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve().parent
# `sam3.*`는 부모 디렉터리(worker/models/)를 sys.path에 넣고 import한다(sam3/__init__.py 참고).
_WORKER_MODELS = _HERE.parents[3] / "worker" / "models"

DATASET_REPO = "Marqo/deepfashion-inshop"
DATASET_FILE = "data/data-00000-of-00001.parquet"
FRONT_VIEW = "1_front"

# 예: MEN_Denim_id_00000080_01_1_front → 상품 id_00000080, 촬영 묶음 01, 시점 1_front
_ITEM_ID = re.compile(r"_(id_\d+)_(\d+)_(\d+_[a-z]+)$")


def category_name(cat1: str | None, cat2: str | None, cat3: str | None) -> str:
    """성별 + 의류 종류. `category3`가 없으면 생략한다."""
    parts = [p.strip().lower() for p in (cat1, cat2, cat3) if p and p.strip()]
    return "_".join(parts)


def select_front_items(
    item_ids: Sequence[str],
    cat1: Sequence[str | None],
    cat2: Sequence[str | None],
    cat3: Sequence[str | None],
) -> tuple[list[int], list[str], list[str]]:
    """상품당 정면 사진 1장을 고른다.

    같은 상품 id에 촬영 묶음이 여럿이면 번호가 가장 작은 묶음의 정면을 쓴다.
    반환: (원본 행 인덱스, 카테고리, 상품 id) — 상품 id 오름차순이고, 순번 id는 이 순서의 1부터다.
    """
    best: dict[str, tuple[str, int]] = {}
    for row, raw in enumerate(item_ids):
        match = _ITEM_ID.search(raw)
        if match is None or match.group(3) != FRONT_VIEW:
            continue
        product, group = match.group(1), match.group(2)
        if product not in best or group < best[product][0]:
            best[product] = (group, row)
    products = sorted(best)
    rows = [best[p][1] for p in products]
    categories = [category_name(cat1[r], cat2[r], cat3[r]) for r in rows]
    return rows, categories, products


def sample_rows(n_total: int, n: int, seed: int) -> np.ndarray:
    """`n_total`개 중 `n`개를 비복원 추출한 행 인덱스(오름차순). `n`이 더 크면 전체."""
    if n >= n_total:
        return np.arange(n_total)
    rng = np.random.default_rng(seed)
    return np.sort(rng.choice(n_total, size=n, replace=False))


def _embed(out: Path, limit: int | None) -> None:
    import pyarrow.parquet as pq
    from huggingface_hub import hf_hub_download
    from PIL import Image

    from rec_eval_data import make_catalog

    sys.path.insert(0, str(_WORKER_MODELS))
    from sam3.garment_embedding import EMBEDDING_MODEL_ID, embed_garment

    path = hf_hub_download(DATASET_REPO, DATASET_FILE, repo_type="dataset")
    meta = pq.read_table(path, columns=["item_ID", "category1", "category2", "category3"])
    rows, categories, products = select_front_items(
        meta.column("item_ID").to_pylist(),
        meta.column("category1").to_pylist(),
        meta.column("category2").to_pylist(),
        meta.column("category3").to_pylist(),
    )
    if limit is not None:
        rows, categories, products = rows[:limit], categories[:limit], products[:limit]
    images = pq.read_table(path, columns=["image"]).column("image")

    vectors = []
    for done, row in enumerate(rows, 1):
        cell = images[row].as_py()
        image = Image.open(io.BytesIO(cell["bytes"])).convert("RGB")
        vectors.append(embed_garment(image))
        if done % 500 == 0:
            print(f"{done}/{len(rows)}", flush=True)

    ids = list(range(1, len(rows) + 1))
    catalog = make_catalog(ids, vectors, categories)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out, ids=catalog.ids, vectors=catalog.vectors, categories=catalog.categories
    )
    with out.with_suffix(".ids.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["product_id", "source_item", "category"])
        writer.writerows(zip(ids, products, categories, strict=True))
    print(f"{len(ids)}건 → {out} (모델 {EMBEDDING_MODEL_ID}, 원본 {meta.num_rows}장)")


def _sample(src: Path, out: Path, n: int, seed: int) -> None:
    with np.load(src, allow_pickle=False) as data:
        ids, vectors, categories = data["ids"], data["vectors"], data["categories"]
    keep = sample_rows(len(ids), n, seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, ids=ids[keep], vectors=vectors[keep], categories=categories[keep])
    print(f"{len(keep)}/{len(ids)}건 → {out} (seed {seed})")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_embed = sub.add_parser("embed", help="DeepFashion In-shop 정면 사진을 임베딩해 npz로 쓴다")
    p_embed.add_argument("--out", required=True, type=Path)
    p_embed.add_argument("--limit", type=int, default=None, help="앞에서 N건만(짧은 확인용)")
    p_sample = sub.add_parser("sample", help="npz에서 N건을 무작위로 골라 새 npz로 쓴다")
    p_sample.add_argument("--src", required=True, type=Path)
    p_sample.add_argument("--out", required=True, type=Path)
    p_sample.add_argument("--n", required=True, type=int)
    p_sample.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    if args.cmd == "embed":
        _embed(args.out, args.limit)
    else:
        _sample(args.src, args.out, args.n, args.seed)


if __name__ == "__main__":
    main()

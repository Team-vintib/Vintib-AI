"""의류 크롭 효과 평가 스크립트 — 분류 정확도가 SAM3 의류 크롭으로 오르는지 잰다.

BE **공개 API**로 노출 상품을 받아 판매자가 지정한 카테고리·색상을 정답으로 삼고, 대표 사진을
(a) 원본 그대로 (b) SAM3 의류 마스크 크롭으로 분류해 비교한다. 분류기·임계값은 워커가 쓰는
것(`worker/models/product_classifier/`)을 그대로 쓴다.

**Claude는 이 스크립트를 실행하지 않는다 — 사용자가 로컬에서 돌린다.** torch·transformers·
SAM3(gated, HF 로그인)·분류 체크포인트가 필요하고, BE에 네트워크로 접근한다. 무거운 의존성은
전부 `main()` 안에서 지연 import하므로 `--help`와 모듈 import는 아무것도 없이 된다.

사용한 BE 공개 엔드포인트(인증 불필요):
- `GET /api/categories` — 카테고리 평탄 목록(id/parentId/nameEn/depth). 소분류 정답 변환용.
- `GET /api/products?page=&size=` — DRAFT 제외 노출 상품 목록(`data.content[].id`, `data.hasNext`).
- `GET /api/products/{id}` — 상세(`data.categoryId`, `data.color`, `data.images[].url/isPrimary/role`).

지연 측정: 이미지 다운로드는 시간에서 뺀다. 첫 이미지로 두 경로를 한 번씩 돌려 모델 로딩·워밍업을
측정 밖에서 끝낸다. 크롭 경로 시간 = SAM3 의류 검출·크롭 + 분류(카테고리+색상).

설계: docs/plans/AI/CH036-registration-pipeline.md §1-A
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from crop_effect_metrics import (
    ItemResult,
    PathResult,
    normalize_color,
    render_markdown,
    resolve_category,
    summarize,
    write_csv,
)

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[3]  # AI/validation/CLASS/garment-crop-effect-check -> 리포 루트
_WORKER_MODELS = _REPO_ROOT / "worker" / "models"
_DEFAULT_OUT_DIR = _HERE / "artifacts"  # .gitignore 처리됨
_HTTP_TIMEOUT_S = 20


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="분류 정확도: 원본 vs SAM3 의류 크롭 (BE 공개 API 상품 기준). "
        "torch/SAM3/체크포인트가 필요하며 사용자가 로컬에서 실행한다."
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("BE_BASE_URL"),
        help="BE 기본 URL(예: https://example.com). 생략 시 환경변수 BE_BASE_URL",
    )
    parser.add_argument("--limit", type=int, default=None, help="평가할 상품 수 상한(기본: 전부)")
    parser.add_argument("--page-size", type=int, default=50, help="목록 페이지 크기(최대 100)")
    parser.add_argument(
        "--category-backend",
        default=os.getenv("PRODUCT_CLASSIFIER_CATEGORY_BACKEND", "clip_finetuned"),
        help="카테고리 백엔드 키(기본 clip_finetuned. mock이면 의미 있는 평가가 아니다)",
    )
    parser.add_argument(
        "--color-backend",
        default=os.getenv("PRODUCT_CLASSIFIER_COLOR_BACKEND", "clip_finetuned"),
        help="색상 백엔드 키(기본 clip_finetuned)",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=_DEFAULT_OUT_DIR, help="CSV·요약 출력 폴더(기본 artifacts/)"
    )
    parser.add_argument("--no-warmup", action="store_true", help="워밍업 호출을 건너뛴다")
    args = parser.parse_args(argv)
    if not 1 <= args.page_size <= 100:
        parser.error("--page-size는 1~100이어야 한다(BE 제한)")
    return args


# --- BE 공개 API ------------------------------------------------------------


def _get_json(base_url: str, path: str, params: dict[str, Any] | None = None) -> Any:
    """BE 응답 래퍼(`{success, data, error}`)에서 `data`만 꺼낸다."""
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_S) as response:  # noqa: S310
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("success"):
        raise RuntimeError(f"BE 오류 응답: {url} -> {body.get('error')}")
    return body["data"]


def fetch_categories(base_url: str) -> list[dict[str, Any]]:
    return _get_json(base_url, "/api/categories")


def iter_product_ids(base_url: str, page_size: int, limit: int | None):
    """노출 상품 id를 페이지 순서대로 낸다."""
    page, yielded = 0, 0
    while True:
        data = _get_json(base_url, "/api/products", {"page": page, "size": page_size})
        for product in data["content"]:
            yield product["id"]
            yielded += 1
            if limit is not None and yielded >= limit:
                return
        if not data.get("hasNext"):
            return
        page += 1


def pick_image_url(images: list[dict[str, Any]]) -> str | None:
    """대표 사진(isPrimary) -> FRONT -> sortOrder 첫 장 순으로 고른다."""
    if not images:
        return None
    ordered = sorted(images, key=lambda i: (i.get("sortOrder") is None, i.get("sortOrder")))
    for predicate in (lambda i: i.get("isPrimary"), lambda i: i.get("role") == "FRONT"):
        for image in ordered:
            if predicate(image) and image.get("url"):
                return image["url"]
    return ordered[0].get("url")


# --- 분류 -------------------------------------------------------------------


def _classify(image, classifier, color_extractor) -> dict[str, Any]:
    """분류 한 번(카테고리+색상). 둘 중 하나만 실패해도 나머지는 채운다."""
    out: dict[str, Any] = {}
    errors = []
    try:
        category = classifier.classify(image)
        out.update(
            sub=category.subcategory.value if category.subcategory else None,
            sub_score=category.score,
            major=category.major.value if category.major else None,
        )
    except Exception as exc:  # noqa: BLE001 — 한 경로의 실패가 전체 평가를 멈추지 않게 한다
        errors.append(f"category: {exc}")
    try:
        color = color_extractor.extract(image)
        out.update(color=color.primary.code, color_score=color.primary.score)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"color: {exc}")
    if errors:
        out["error"] = "; ".join(errors)
    return out


def run_original(image, classifier, color_extractor) -> PathResult:
    started = time.perf_counter()
    fields = _classify(image, classifier, color_extractor)
    latency_ms = (time.perf_counter() - started) * 1000
    return PathResult(latency_ms=latency_ms, **fields)


def run_crop(image, segmenter, classifier, color_extractor) -> tuple[PathResult, bool]:
    """SAM3 의류 크롭 후 분류. 의류를 못 찾으면 원본으로 폴백한다(crop_found=False)."""
    started = time.perf_counter()
    try:
        garment = segmenter.crop_garment(image)
    except Exception as exc:  # noqa: BLE001
        return PathResult(error=f"crop: {exc}"), False
    target = garment.image if garment is not None else image
    fields = _classify(target, classifier, color_extractor)
    latency_ms = (time.perf_counter() - started) * 1000
    return PathResult(latency_ms=latency_ms, **fields), garment is not None


def _load_worker_modules(args: argparse.Namespace):
    """무거운 의존성은 여기서만 import한다(--help·모듈 import는 아무것도 필요 없다)."""
    sys.path.insert(0, str(_WORKER_MODELS))
    from product_classifier.classifier import build_classifier
    from product_classifier.color import PALETTE, build_color_extractor
    from product_classifier.thresholds import CATEGORY_THRESHOLDS, COLOR_THRESHOLDS
    from sam3.segmenter import build_segmenter

    classifier = build_classifier(args.category_backend)
    color_extractor = build_color_extractor(args.color_backend)
    segmenter = build_segmenter("sam3_pcs")
    return (
        classifier,
        color_extractor,
        segmenter,
        set(PALETTE),
        CATEGORY_THRESHOLDS,
        COLOR_THRESHOLDS,
    )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.base_url:
        print("BE 기본 URL이 필요하다: --base-url 또는 환경변수 BE_BASE_URL", file=sys.stderr)
        return 2
    if args.category_backend == "mock" or args.color_backend == "mock":
        print("경고: mock 백엔드는 항상 score=0.0이라 평가 결과가 의미 없다.", file=sys.stderr)

    classifier, color_extractor, segmenter, palette, category_thr, color_thr = _load_worker_modules(
        args
    )
    from sam3.segmenter import load_source_image

    categories = fetch_categories(args.base_url)
    items: list[ItemResult] = []
    skipped = {"no_image": 0, "no_category_gt": 0, "image_load_failed": 0}
    warmed = args.no_warmup

    for product_id in iter_product_ids(args.base_url, args.page_size, args.limit):
        detail = _get_json(args.base_url, f"/api/products/{product_id}")
        gt_sub, gt_major = resolve_category(detail.get("categoryId"), categories)
        if gt_sub is None:
            skipped["no_category_gt"] += 1
            continue
        image_url = pick_image_url(detail.get("images") or [])
        if image_url is None:
            skipped["no_image"] += 1
            continue
        try:
            image = load_source_image(image_url)
        except Exception as exc:  # noqa: BLE001
            print(f"[skip] {product_id}: 이미지 로드 실패 {exc}", file=sys.stderr)
            skipped["image_load_failed"] += 1
            continue

        if not warmed:  # 모델 로딩·첫 호출 지연을 측정에서 뺀다
            run_original(image, classifier, color_extractor)
            run_crop(image, segmenter, classifier, color_extractor)
            warmed = True

        original = run_original(image, classifier, color_extractor)
        crop, crop_found = run_crop(image, segmenter, classifier, color_extractor)
        items.append(
            ItemResult(
                product_id=product_id,
                image_url=image_url,
                gt_sub=gt_sub,
                gt_major=gt_major,
                gt_color=normalize_color(detail.get("color"), palette),
                original=original,
                crop=crop,
                crop_found=crop_found,
            )
        )
        print(
            f"[{len(items)}] product={product_id} gt={gt_sub} "
            f"orig={original.sub} crop={crop.sub} crop_found={crop_found}"
        )

    if not items:
        print("평가할 상품이 없다.", file=sys.stderr)
        return 1

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    csv_path = args.out_dir / f"crop_effect_items_{stamp}.csv"
    md_path = args.out_dir / f"crop_effect_summary_{stamp}.md"
    write_csv(items, csv_path)
    summary = summarize(items, dict(category_thr), dict(color_thr))
    meta = {
        "실행 시각": stamp,
        "BE": args.base_url,
        "카테고리 백엔드": args.category_backend,
        "색상 백엔드": args.color_backend,
        "건너뛴 상품": ", ".join(f"{k}={v}" for k, v in skipped.items()),
    }
    markdown = render_markdown(summary, meta)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"\nCSV: {csv_path}\n요약: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

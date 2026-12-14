"""빅쿼리(정비 DB)의 캠프별 부품 재고로 앱 캠프 재고를 갱신한다 — 태블로 동기화 대신 (2026-12-14).

이 PC에 회사 계정으로 gcloud 로그인이 돼 있어야 한다 (bq 명령으로 조회). 캠프 목록은 지금 앱의 캠프를 그대로
쓰고, 빅쿼리에만 있는 캠프는 --extra로 넣을 때만 담는다. 덮어쓰기 전 기존 데이터는 data_backups에 남는다.

    python scripts/sync_bigquery_inventory.py                       # 미리보기 (DB 변경 없음)
    python scripts/sync_bigquery_inventory.py --apply               # 실제 반영
    python scripts/sync_bigquery_inventory.py --extra 광주2캠프 --apply
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)  # .streamlit/secrets.toml을 찾도록

from app_data import backup_data_before_overwrite, load_data, save_data  # noqa: E402
from bigquery_inventory import fetch_bigquery_inventory  # noqa: E402
from boxhero import apply_boxhero_names_to_inventory  # noqa: E402


def _camp_totals(inv):
    tot = {}
    for it in inv["items"]:
        for camp, v in it["x"].items():
            tot[camp] = tot.get(camp, 0) + v[0]
    return tot


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="실제로 앱 재고를 덮어쓴다 (없으면 미리보기만)")
    ap.add_argument("--extra", nargs="*", default=[], help="지금 앱에 없는 캠프 중 같이 담을 캠프")
    args = ap.parse_args()

    current = load_data("inventory")
    camps = current["campsOrder"] if current else None
    parsed, info = fetch_bigquery_inventory(camps, args.extra)
    try:
        parsed = apply_boxhero_names_to_inventory(parsed)  # 품명은 지금처럼 박스히어로 기준
    except Exception as e:
        print(f"(박스히어로 품명 적용 건너뜀: {e})")

    new_tot, old_tot = _camp_totals(parsed), _camp_totals(current) if current else {}
    print(f"빅쿼리 재고: 품목 {len(parsed['items']):,}개 · 캠프 {len(parsed['campsOrder'])}곳 · "
          f"총 {sum(new_tot.values()):,}개 (지금 앱 {sum(old_tot.values()):,}개, 앱 기준 {current and current['updatedAt'][:16]})")
    print(f"{'캠프':<12}{'지금 앱':>10}{'빅쿼리':>10}{'차이':>9}  빅쿼리 마지막 변경")
    for c in parsed["campsOrder"]:
        o, n = old_tot.get(c, 0), new_tot.get(c, 0)
        print(f"{c:<12}{o:>10,}{n:>10,}{n - o:>+9,}  {info['camp_latest_update'].get(c, '')[:16]}")
    if info["missing_camps"]:
        print("빅쿼리에 없는 캠프 (재고 0으로 빠짐):", ", ".join(info["missing_camps"]))
    if info["other_camps"]:
        print("빅쿼리에만 있고 안 담은 캠프:",
              ", ".join(f"{c}({info['camp_latest_update'].get(c, '')[:10]})" for c in info["other_camps"]))
    print(f"음수 재고 칸: {info['negative_cells']}개 (원본 그대로)")

    if not args.apply:
        print("\n미리보기예요. 반영하려면 --apply 를 붙여 다시 실행하세요.")
        return
    backup_data_before_overwrite("inventory", "빅쿼리 동기화")
    save_data("inventory", parsed)
    print("\n앱 캠프 재고를 빅쿼리 기준으로 바꿨어요. (이전 데이터는 data_backups에 백업)")


if __name__ == "__main__":
    main()

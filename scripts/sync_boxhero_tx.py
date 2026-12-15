"""박스히어로 입고·출고 새 건을 앱 DB에 받는다 (창고 현황 > 입출고 내역 버튼과 같은 동작).

PC 자동 반영(scripts/sync_bigquery_inventory_auto.bat, 하루 3번)에서 같이 실행한다. 빅쿼리와 달리
회사 계정 로그인이 필요 없고 박스히어로 토큰(.streamlit/secrets.toml)만 있으면 된다.

    python scripts/sync_boxhero_tx.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)  # .streamlit/secrets.toml을 찾도록

from boxhero import last_out_tx_time, sync_boxhero_tx  # noqa: E402


def main():
    n_out, n_in = sync_boxhero_tx()
    last_out, last_in = last_out_tx_time("out"), last_out_tx_time("in")
    print(f"박스히어로 새 출고 {n_out:,}건 · 입고 {n_in:,}건 저장 "
          f"(저장된 출고 {int(last_out['n']):,}건, 최근 {last_out['t']} / 입고 {int(last_in['n']):,}건, 최근 {last_in['t']})")


if __name__ == "__main__":
    main()

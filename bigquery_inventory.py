"""빅쿼리(정비 DB 정리본)에서 캠프별 부품 재고를 받아 앱 재고 구조로 바꾼다 (2026-12-14).

태블로 '재고 내역_ver2'가 레드시프트 종료로 2026-12-01부터 갱신되지 않아, 플랫폼엔지니어링팀 안내대로
같은 원천(정비 DB)을 빅쿼리에서 읽는다. 태블로와 SKU·캠프 이름이 같고, 금액도 같은 계산(수량 × 부품 단가)이다.

- 재고: gbike-data-prod.silver_gcoo.silver_gcoo_maintenance_inventories (지금 수량만 있음, 음수 있음)
- 캠프: silver_gcoo_maintenance_camps (maintenance_camp_id로 연결, 지운 캠프는 is_deleted)
- 부품: silver_gcoo_maintenance_parts (이름·단가)

조회는 이 PC에 로그인된 본인 회사 계정의 bq 명령으로 한다 (배포된 앱 서버에서는 못 돈다 —
서버용 계정이 없어서). 결과는 parse_tableau_inventory와 같은 구조라 그대로 save_data("inventory")에 쓸 수 있다.
"""

import json
import os
import shutil
import subprocess
from datetime import datetime

INVENTORY_SQL = """
SELECT c.camp_name, c.team_name, i.sku, p.part_name, p.price, i.quantity,
       FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%S', i.updated_at, 'Asia/Seoul') AS updated_kst
FROM `gbike-data-prod.silver_gcoo.silver_gcoo_maintenance_inventories` i
JOIN `gbike-data-prod.silver_gcoo.silver_gcoo_maintenance_camps` c USING (maintenance_camp_id)
LEFT JOIN `gbike-data-prod.silver_gcoo.silver_gcoo_maintenance_parts` p ON p.sku = i.sku AND NOT p.is_deleted
WHERE NOT i.is_deleted AND NOT c.is_deleted
"""


def bq_path():
    """bq 명령 경로. PATH에 없으면 구글 클라우드 SDK 기본 설치 위치를 본다."""
    found = shutil.which("bq")
    if found:
        return found
    cand = os.path.expandvars(r"%LOCALAPPDATA%\Google\Cloud SDK\google-cloud-sdk\bin\bq.cmd")
    return cand if os.path.exists(cand) else None


def bigquery_available():
    return bq_path() is not None


def run_bq(sql, max_rows=200000):
    """bq query를 JSON으로 실행해 행 목록을 돌려준다. 읽기 전용, 20GB 상한 (본사 조회 지침)."""
    bq = bq_path()
    if not bq:
        raise RuntimeError("bq 명령을 찾을 수 없어요. 구글 클라우드 SDK 설치와 로그인이 필요해요.")
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(bq) + os.pathsep + env.get("PATH", "")  # bq가 내부에서 gcloud를 찾는다
    one_line = " ".join(sql.split())  # Windows bq.cmd는 여러 줄 인자를 자른다
    out = subprocess.run(
        [bq, "query", "--use_legacy_sql=false", "--maximum_bytes_billed=20000000000", "--format=json",
         f"--max_rows={max_rows}", one_line],
        capture_output=True, env=env, timeout=600,
    )
    text = out.stdout.decode("utf-8", "replace")
    start = text.find("[")
    if out.returncode != 0 or start < 0:
        err = (out.stderr.decode("utf-8", "replace") + text).strip().splitlines()
        msg = " / ".join(l for l in err if "Warning" not in l and "warn" not in l)[-500:]
        if any(k in msg.lower() for k in ("reauth", "login", "credentials", "refresh")):
            msg += ("\n→ 회사 계정 로그인이 만료됐을 수 있어요. PowerShell에서 아래를 실행해 다시 로그인한 뒤 재시도하세요:\n"
                    '  & "$env:LOCALAPPDATA\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd" auth login')
        raise RuntimeError("빅쿼리 조회 실패: " + msg)
    return json.loads(text[start:])


def fetch_bigquery_inventory(camps_order=None, extra_camps=()):
    """빅쿼리 재고를 앱 구조로. camps_order를 주면 그 캠프(+extra_camps)만, 그 순서대로 담는다 —
    빅쿼리에는 문 닫은 캠프·정비 거점 등 태블로 뷰에 없던 캠프도 남아 있어서 기본은 기존 캠프 목록을 따른다.
    반환: (parsed, info) — info에는 빠진 캠프·최신 갱신 시각 등 확인용 정보."""
    rows = run_bq(INVENTORY_SQL)
    by_camp_team, latest = {}, {}
    for r in rows:
        by_camp_team.setdefault(r["camp_name"], r["team_name"])
        u = r.get("updated_kst") or ""
        latest[r["camp_name"]] = max(latest.get(r["camp_name"], ""), u)

    if camps_order:
        keep = list(camps_order) + [c for c in extra_camps if c not in camps_order]
    else:
        keep = sorted(by_camp_team)
    keep_set = set(keep)

    items_by_sku = {}
    for r in rows:
        camp = r["camp_name"]
        if camp not in keep_set:
            continue
        q = int(r["quantity"] or 0)
        price = int(float(r["price"])) if r.get("price") not in (None, "") else 0
        it = items_by_sku.setdefault(r["sku"], {"n": (r.get("part_name") or r["sku"]).strip(), "c": r["sku"], "x": {}})
        if q != 0:
            it["x"][camp] = [q, q * price]
    items = []
    for it in items_by_sku.values():
        it["q"] = sum(v[0] for v in it["x"].values())
        it["a"] = sum(v[1] for v in it["x"].values())
        items.append(it)
    items.sort(key=lambda it: it["n"])

    camps_present = [c for c in keep if c in by_camp_team]
    camp_to_team = {c: by_camp_team[c] for c in camps_present}
    teams = list(dict.fromkeys(camp_to_team.values()))
    parsed = {
        "updatedAt": datetime.now().isoformat(),
        "source": "bigquery",
        "teams": teams,
        "campToTeam": camp_to_team,
        "campsOrder": camps_present,
        "items": items,
    }
    info = {
        "missing_camps": [c for c in keep if c not in by_camp_team],          # 목록엔 있는데 빅쿼리에 없음
        "other_camps": sorted(set(by_camp_team) - keep_set),                  # 빅쿼리엔 있는데 안 담은 캠프
        "camp_latest_update": latest,
        "negative_cells": sum(1 for it in items for v in it["x"].values() if v[0] < 0),
    }
    return parsed, info

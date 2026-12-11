"""입고 예정 (inbound_schedule) — PI(선적) 단위로 "언제, 무엇이, 몇 개" 들어올지 관리한다.

PO 한 줄이 여러 PI로 나뉘어 오기도 해서(예: 1,005개 중 이번 PI 660개), 예정은 PO 줄과 따로
PI × 품목 × 수량 × 예정일 한 줄씩 둔다. 물류팀·담당자가 '입고 확인'을 누르면 그 수량만큼
purchase_receipts(source='app')에 입고 기록을 남기고 예정 줄은 입고 완료로 넘어간다.
"""

import re

import openpyxl
import pandas as pd
from sqlalchemy import text

from db import get_db_connection

PAY_STATUSES = ["지급 완료", "지급 예정"]
STATUS_LABEL = {"scheduled": "입고 예정", "received": "입고 완료", "cancelled": "취소"}


def list_schedule():
    conn = get_db_connection()
    df = conn.query(
        """
        select s.*, l.line_no, coalesce(l.item_code, c.sku) as sku, l.qty as po_qty, l.destination
        from inbound_schedule s
        left join purchase_lines l on l.id = s.line_id
        left join parts_catalog c on c.package_no = l.mfr_pn
        order by s.eta_on nulls last, s.pi_no, s.id
        """,
        ttl=0,
    )
    for col in ["eta_on", "received_on"]:
        df[col] = pd.to_datetime(df[col], errors="coerce")
    for col in ["qty", "received_qty", "po_qty"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def open_eta_by_line():
    """PO 줄별 가장 이른 '입고 예정' 날짜 — 미입고 현황의 예상 입고일에 쓴다. 표가 없거나 실패하면 빈 값."""
    try:
        conn = get_db_connection()
        df = conn.query(
            "select line_id, min(eta_on) as eta_on, string_agg(distinct pi_no, ', ') as pi_nos "
            "from inbound_schedule where status = 'scheduled' and line_id is not null group by line_id",
            ttl=0,
        )
        df["eta_on"] = pd.to_datetime(df["eta_on"], errors="coerce")
        return df
    except Exception:
        return pd.DataFrame(columns=["line_id", "eta_on", "pi_nos"])


def add_schedule_rows(rows, created_by):
    """rows: [{pi_no, po_no, line_id, mfr_pn, item_name, qty, eta_on, pay_status, note}]"""
    conn = get_db_connection()
    with conn.session as s:
        for r in rows:
            s.execute(
                text(
                    """
                    insert into inbound_schedule
                        (pi_no, po_no, line_id, mfr_pn, item_name, qty, eta_on, pay_status, note, created_by)
                    values (:pi, :po, :line, :pn, :name, :qty, :eta, :pay, :note, :by)
                    """
                ),
                {"pi": r["pi_no"], "po": r.get("po_no"), "line": int(r["line_id"]) if r.get("line_id") else None,
                 "pn": r.get("mfr_pn"), "name": r.get("item_name"), "qty": float(r["qty"]), "eta": r.get("eta_on"),
                 "pay": r.get("pay_status"), "note": r.get("note") or None, "by": created_by},
            )
        s.commit()


def update_pi(pi_no, eta_on=None, pay_status=None):
    """PI 전체(아직 입고 안 된 줄)의 예정일·지급 상태를 바꾼다."""
    sets, params = [], {"pi": pi_no}
    if eta_on is not None:
        sets.append("eta_on = :eta"); params["eta"] = eta_on
    if pay_status is not None:
        sets.append("pay_status = :pay"); params["pay"] = pay_status
    if not sets:
        return
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text(f"update inbound_schedule set {', '.join(sets)}, updated_at = now() "
                       "where pi_no = :pi and status = 'scheduled'"), params)
        s.commit()


def delete_pi(pi_no):
    """아직 입고 확인 안 된 줄만 지운다 (입고 완료 줄은 입고 기록과 묶여 있어 남긴다)."""
    conn = get_db_connection()
    with conn.session as s:
        n = s.execute(text("delete from inbound_schedule where pi_no = :pi and status = 'scheduled'"),
                      {"pi": pi_no}).rowcount
        s.commit()
    return n


def confirm_receipt(items, received_on, received_by):
    """items: [(schedule_id, 입고 수량)] — 줄마다 purchase_receipts에 입고를 남기고 예정 줄을 입고 완료로.
    PO 줄과 연결이 없는 예정 줄은 입고 기록 없이 상태만 바꾼다. 처리한 줄 수를 돌려준다."""
    conn = get_db_connection()
    done = 0
    with conn.session as s:
        for sid, qty in items:
            row = s.execute(text("select line_id, status from inbound_schedule where id = :id for update"),
                            {"id": int(sid)}).first()
            if row is None or row.status != "scheduled":
                continue
            receipt_id = None
            if row.line_id is not None and qty > 0:
                receipt_id = s.execute(
                    text("insert into purchase_receipts (line_id, qty, received_on, location, source, entered_by) "
                         "values (:l, :q, :d, '입고 예정 확인', 'app', :by) returning id"),
                    {"l": int(row.line_id), "q": float(qty), "d": received_on, "by": received_by},
                ).scalar()
            s.execute(
                text("update inbound_schedule set status = 'received', received_qty = :q, received_on = :d, "
                     "received_by = :by, receipt_id = :rid, updated_at = now() where id = :id"),
                {"q": float(qty), "d": received_on, "by": received_by, "rid": receipt_id, "id": int(sid)},
            )
            done += 1
        s.commit()
    return done


def undo_receipt(schedule_ids):
    """입고 확인을 되돌린다: 그때 만든 입고 기록을 지우고 다시 '입고 예정'으로."""
    conn = get_db_connection()
    with conn.session as s:
        for sid in schedule_ids:
            rid = s.execute(text("select receipt_id from inbound_schedule where id = :id and status = 'received'"),
                            {"id": int(sid)}).scalar()
            if rid:
                s.execute(text("delete from purchase_receipts where id = :r and source = 'app'"), {"r": int(rid)})
            s.execute(
                text("update inbound_schedule set status = 'scheduled', received_qty = null, received_on = null, "
                     "received_by = null, receipt_id = null, updated_at = now() where id = :id and status = 'received'"),
                {"id": int(sid)},
            )
        s.commit()


# ---------------- PI 엑셀 읽기 ----------------

def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_pi_excel(file):
    """나인봇(세그웨이) PI 양식: 'Invoice No.', 'Contract No.'(PO번호) 머리글 + 'No. | SKU | 설명 | … | QTY' 표.
    줄마다 앞에서부터 [번호, SKU, 중문 설명, 영문 설명, MPQ, (박스 수), 수량(pcs), 단가…]가 오는데, 박스 수 칸이 없는
    양식도 있어 MPQ×박스 = 수량 관계로 수량 칸을 고른다. 반환: (pi_no, po_no, DataFrame[mfr_pn, desc, qty])"""
    ws = openpyxl.load_workbook(file, read_only=True, data_only=True).worksheets[0]
    pi_no = po_no = None
    rows, in_table = [], False
    for r in ws.iter_rows(values_only=True):
        v = [x for x in r if x is not None and str(x).strip() != ""]
        if not v:
            continue
        if "Invoice No." in v and v.index("Invoice No.") + 1 < len(v):
            pi_no = str(v[v.index("Invoice No.") + 1]).strip()
        if "Contract No." in v and v.index("Contract No.") + 1 < len(v):
            po_no = re.sub(r"^GBIKE-", "", str(v[v.index("Contract No.") + 1]).strip())
        if v[0] == "No." and "SKU" in v:
            in_table = True
            continue
        if not in_table:
            continue
        if str(v[0]).strip().upper().startswith("TOTAL"):
            break
        if _num(v[0]) is None or len(v) < 7:
            continue
        nums = [_num(x) for x in v[4:8]]
        if None not in nums[:3] and abs(nums[0] * nums[1] - nums[2]) < 1e-6:
            qty = nums[2]          # MPQ, 박스 수, 수량
        else:
            qty = nums[1]          # MPQ, 수량
        rows.append({"mfr_pn": str(v[1]).strip(), "desc": f"{v[3]}" if len(v) > 3 else "", "qty": qty})
    return pi_no, po_no, pd.DataFrame(rows, columns=["mfr_pn", "desc", "qty"])


def match_pi_rows(po_no, pi_rows, lines):
    """PI 줄을 같은 PO의 PO 줄(제조사 PN)에 붙인다. lines는 load_purchase_lines() 결과."""
    po_lines = lines[lines["po_no"] == po_no]
    by_pn = {str(pn).strip().upper(): r for pn, r in zip(po_lines["mfr_pn"], po_lines.to_dict("records")) if pd.notna(pn)}
    out = []
    for r in pi_rows.to_dict("records"):
        hit = by_pn.get(r["mfr_pn"].upper())
        out.append({**r, "line_id": hit["id"] if hit else None, "item_name": hit["item_name"] if hit else None,
                    "po_qty": hit["qty"] if hit else None})
    return pd.DataFrame(out), po_lines

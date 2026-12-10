"""재고이관(캠프<>캠프) 거절 분석 — 거절한 캠프가 그 품목을 거절 이후 실제로 쓰는지 추적.

단위는 (거절한 캠프, 품목) 쌍. 최초 거절일이 속한 주부터 그 캠프의 주간 사용량(usage_facts)을
따라가고, 비교용으로 거절 전 8주 주평균과 현재 보유 재고를 같이 본다 — 재고는 있는데 안 쓰면서
거절했다면 재고를 쥐고 있는 것.

사용량 주차(해당주)는 일요일 시작 주차라서 날짜에서 바로 계산한다 (formatting.weeknum).

재고 이력은 주간 재고 금액 기록(inventory_value_snapshots, source='camp')을 쓴다. 한 주에 한 번,
그 주에 마지막으로 갱신된 날짜(snapshot_date)의 수량이 남고, 재고 0인 품목은 행을 저장하지 않으므로
기록이 있는 날짜에 행이 없으면 0개다."""

from bisect import bisect_right
from datetime import timedelta

import pandas as pd
import streamlit as st

from db import get_db_connection
from formatting import KST, week_label, week_start, week_start_of

BEFORE_WEEKS = 8


@st.cache_data(ttl=60, show_spinner=False)
def load_rejections():
    conn = get_db_connection()
    return conn.query(
        """
        select id, item_code, item_name, from_camp, to_camp, qty, requested_qty,
               approved_at, approved_by, reject_reason
        from transfer_requests where status = 'rejected'
        """,
        ttl=0,
    )


@st.cache_data(ttl=60, show_spinner=False)
def load_decided_requests():
    """처리가 끝난(승인=이동중·입고완료, 또는 거절) 이관 요청의 보낸/받는 캠프와 결과."""
    conn = get_db_connection()
    df = conn.query(
        "select from_camp, to_camp, status from transfer_requests "
        "where status in ('in_transit', 'completed', 'rejected')",
        ttl=0,
    )
    df["approved"] = df["status"] != "rejected"
    return df


def camp_decision_stats(decided):
    """캠프별 승인/거절 집계. 요청을 받은 쪽(보내는 캠프) 기준과 요청한 쪽 기준을 같이 낸다."""
    def agg(col, ok_label, no_label, rate_label):
        g = decided.groupby(col)["approved"].agg(["sum", "count"])
        out = pd.DataFrame({ok_label: g["sum"].astype(int), no_label: (g["count"] - g["sum"]).astype(int)})
        out[rate_label] = (g["sum"] / g["count"] * 100).round(1)
        return out

    sent = agg("from_camp", "승인 횟수", "거절 횟수", "승인율(%)")
    asked = agg("to_camp", "승인받은 횟수", "거절당한 횟수", "승인받은 비율(%)")
    out = sent.join(asked, how="outer")
    counts = ["승인 횟수", "거절 횟수", "승인받은 횟수", "거절당한 횟수"]
    out[counts] = out[counts].fillna(0).astype(int)  # 한쪽에만 등장한 캠프는 0건 (비율은 빈칸으로 둠)
    out["요청받은 횟수"] = out["승인 횟수"] + out["거절 횟수"]
    out["요청 횟수"] = out["승인받은 횟수"] + out["거절당한 횟수"]
    cols = ["요청받은 횟수", "승인 횟수", "거절 횟수", "승인율(%)",
            "요청 횟수", "승인받은 횟수", "거절당한 횟수", "승인받은 비율(%)"]
    return out[cols].reset_index(names="캠프")


@st.cache_data(ttl=600, show_spinner=False)
def load_weekly_usage(camps, codes):
    """(캠프, 품목코드 대문자, 주 시작일)별 사용 수량. camps/codes는 캐시 키가 되도록 tuple."""
    if not camps or not codes:
        return pd.DataFrame(columns=["camp", "code", "week_start", "qty"])
    conn = get_db_connection()
    df = conn.query(
        """
        select camp, upper(item_code) as code, year, week, sum(qty) as qty
        from usage_facts
        where camp = any(:camps) and upper(item_code) = any(:codes)
        group by camp, upper(item_code), year, week
        """,
        params={"camps": list(camps), "codes": list(codes)},
        ttl=0,
    )
    if df.empty:
        return pd.DataFrame(columns=["camp", "code", "week_start", "qty"])
    df["week_start"] = [week_start(int(y), int(w)) for y, w in zip(df["year"], df["week"])]
    df["qty"] = pd.to_numeric(df["qty"])
    return df[["camp", "code", "week_start", "qty"]]


@st.cache_data(ttl=600, show_spinner=False)
def latest_usage_week():
    """사용량 데이터가 있는 마지막 주의 시작일 (없으면 None)."""
    conn = get_db_connection()
    r = conn.query(
        "select year, week from usage_facts order by year desc, week desc limit 1", ttl=0
    )
    return None if r.empty else week_start(int(r.iloc[0]["year"]), int(r.iloc[0]["week"]))


@st.cache_data(ttl=600, show_spinner=False)
def load_stock_snapshots(camps, codes):
    """캠프 재고 주간 기록. (기록 날짜 목록 오름차순, {(캠프, 품목코드 대문자, 날짜): 수량})."""
    conn = get_db_connection()
    dates = conn.query(
        "select distinct snapshot_date from inventory_value_snapshots where source = 'camp' order by 1",
        ttl=0,
    )
    dates = [pd.Timestamp(d).date() for d in dates["snapshot_date"]]
    if not camps or not codes:
        return dates, {}
    df = conn.query(
        """
        select camp, upper(item_code) as code, snapshot_date, sum(qty) as qty
        from inventory_value_snapshots
        where source = 'camp' and camp = any(:camps) and upper(item_code) = any(:codes)
        group by camp, upper(item_code), snapshot_date
        """,
        params={"camps": list(camps), "codes": list(codes)},
        ttl=0,
    )
    snap = {
        (c, k, pd.Timestamp(d).date()): float(q)
        for c, k, d, q in zip(df["camp"], df["code"], df["snapshot_date"], df["qty"])
    }
    return dates, snap


def stock_at(stock, camp, code, d):
    """d 날짜(포함) 이전 마지막 재고 기록의 (수량, 기록 날짜). 그 전 기록이 없으면 (None, None)."""
    dates, snap = stock
    i = bisect_right(dates, d) - 1
    if i < 0:
        return None, None
    return snap.get((camp, code, dates[i]), 0), dates[i]


def week_end_stock(stock, camp, code, ws):
    """사용량 주(일~토, ws 시작)의 주말 재고: ws 다음날~다음 주 일요일 사이 마지막 기록. 없으면 None."""
    qty, d = stock_at(stock, camp, code, ws + timedelta(days=7))
    return qty if d is not None and d > ws else None


def build_tracking(rej, stock_lookup):
    """(거절한 캠프, 품목) 쌍별 추적 표와 주간 사용량 원본을 만든다.
    stock_lookup(camp, code_upper) -> 현재 보유 수량"""
    rej = rej.copy()
    rej["code"] = rej["item_code"].str.strip().str.upper()
    rej["date"] = pd.to_datetime(rej["approved_at"], utc=True).dt.tz_convert(KST).dt.date
    rej["rqty"] = pd.to_numeric(rej["requested_qty"]).fillna(pd.to_numeric(rej["qty"]))
    pairs = (
        rej.sort_values("date")
        .groupby(["from_camp", "code"], as_index=False)
        .agg(
            item_name=("item_name", "last"),
            reject_count=("id", "count"),
            reject_qty=("rqty", "sum"),
            first_date=("date", "min"),
            last_date=("date", "max"),
            requesters=("to_camp", lambda s: ", ".join(dict.fromkeys(s))),
            last_reason=("reject_reason", lambda s: next((x for x in reversed(list(s)) if pd.notna(x)), None)),
        )
    )
    camps, codes = tuple(sorted(pairs["from_camp"].unique())), tuple(sorted(pairs["code"].unique()))
    weekly = load_weekly_usage(camps, codes)
    stock = load_stock_snapshots(camps, codes)
    last_wk = latest_usage_week()

    rows = []
    for p in pairs.itertuples():
        w0 = week_start_of(p.first_date)
        series = weekly[(weekly["camp"] == p.from_camp) & (weekly["code"] == p.code)]
        before = series[(series["week_start"] < w0) & (series["week_start"] >= w0 - timedelta(weeks=BEFORE_WEEKS))]
        after = series[series["week_start"] >= w0]
        n_after = 0 if last_wk is None or last_wk < w0 else (last_wk - w0).days // 7 + 1
        rej_stock, rej_stock_date = stock_at(stock, p.from_camp, p.code, p.first_date)
        now_stock = stock_lookup(p.from_camp, p.code)
        rows.append({
            "거절한 캠프": p.from_camp,
            "SKU": p.code,
            "품목명": p.item_name,
            "거절 횟수": p.reject_count,
            "거절 수량": p.reject_qty,
            "최초 거절일": p.first_date,
            "요청한 캠프": p.requesters,
            "거절일 재고": rej_stock,
            "재고 기준일": rej_stock_date,
            "현재 보유": now_stock,
            "재고 변화": (now_stock - rej_stock) if rej_stock is not None else None,
            "거절 전 주평균": before["qty"].sum() / BEFORE_WEEKS,
            "거절 후 주평균": (after["qty"].sum() / n_after) if n_after else None,
            "거절 후 누적 사용": after["qty"].sum() if n_after else None,
            "거절 후 데이터 주수": n_after,
            "최근 거절 사유": p.last_reason,
        })
    return pd.DataFrame(rows), weekly, last_wk, stock


def build_weekly_matrix(track, weekly, last_wk, stock):
    """(거절한 캠프, 품목) 한 줄에 최초 거절 주부터 주차별 사용량·주말 재고를 옆으로 펼친 추적표와
    주 표시 이름 목록('41W' …)을 돌려준다.
    거절 전 주는 빈칸, 사용량이 아직 안 올라온 주는 사용량만 빈칸."""
    if track.empty:
        return track, []
    dates = stock[0]
    w_first = min(week_start_of(d) for d in track["최초 거절일"])
    ends = [w_first] + ([last_wk] if last_wk else []) + ([week_start_of(dates[-1] - timedelta(days=1))] if dates else [])
    weeks = [w_first + timedelta(weeks=i) for i in range((max(ends) - w_first).days // 7 + 1)]
    used = {(c, k, w): q for c, k, w, q in zip(weekly["camp"], weekly["code"], weekly["week_start"], weekly["qty"])}
    multi_year = len({w.year for w in weeks}) > 1
    labels = [week_label(w, multi_year) for w in weeks]

    rows = []
    for r in track.to_dict("records"):
        camp, code = r["거절한 캠프"], r["SKU"]
        w0 = week_start_of(r["최초 거절일"])
        row = {k: r[k] for k in ["거절한 캠프", "SKU", "품목명", "최초 거절일", "거절 수량", "거절일 재고"]}
        for w, lab in zip(weeks, labels):
            after = w >= w0
            row[f"{lab} 사용"] = (used.get((camp, code, w), 0) if last_wk and w <= last_wk else None) if after else None
            row[f"{lab} 재고"] = week_end_stock(stock, camp, code, w) if after else None
        row["현재 보유"] = r["현재 보유"]
        rows.append(row)
    return pd.DataFrame(rows), labels

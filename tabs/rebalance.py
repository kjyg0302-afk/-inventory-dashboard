"""재고이관(캠프<>캠프) 탭."""

import io
from datetime import timedelta

import altair as alt
import pandas as pd
import streamlit as st

from auth import NO_STOCK_ACCOUNTS
from formatting import (
    KST,
    ACCENT,
    ACCENT_2,
    CHART_GRID,
    CHART_MUTED,
    fmt_int,
    fmt_request_timeline,
    fmt_transfer_qty,
    render_trend_chart,
    week_label,
)
from reject_analysis import (
    BEFORE_WEEKS,
    build_tracking,
    build_weekly_matrix,
    camp_decision_stats,
    load_decided_requests,
    load_rejections,
    week_end_stock,
    week_start_of,
)
from procurement import incoming_for_sku, load_purchase_lines
from usage_calc import get_usage_for_code
from transfers import (
    list_all_transfer_requests,
    list_transfer_requests,
    list_transfer_requests_for_camp,
    create_transfer_request,
)
from rendering import render_pending_request_row, render_in_transit_request_row


def _render_reject_analysis(data):
    rej = load_rejections()
    if rej.empty:
        st.caption("아직 거절된 이관 요청이 없어요.")
        return

    st.markdown("**캠프별 승인·거절 현황**")
    stats = camp_decision_stats(load_decided_requests()).sort_values(
        ["요청받은 횟수", "요청 횟수"], ascending=False
    )
    st.dataframe(
        stats,
        hide_index=True,
        column_config={
            "요청받은 횟수": st.column_config.NumberColumn(format="%d건"),
            "요청 횟수": st.column_config.NumberColumn(format="%d건"),
            "승인 횟수": st.column_config.NumberColumn(format="%d건"),
            "거절 횟수": st.column_config.NumberColumn(format="%d건"),
            "승인율(%)": st.column_config.ProgressColumn("승인율", format="%.1f%%", min_value=0, max_value=100),
            "승인받은 횟수": st.column_config.NumberColumn(format="%d건"),
            "거절당한 횟수": st.column_config.NumberColumn(format="%d건"),
            "승인받은 비율(%)": st.column_config.ProgressColumn("승인받은 비율", format="%.1f%%", min_value=0, max_value=100),
        },
    )
    st.caption(
        "요청받은 횟수(= 승인 + 거절)·승인율은 요청을 받은(보내는) 캠프 기준, "
        "요청 횟수(= 승인받은 + 거절당한)·승인받은 비율은 요청한 캠프 기준이에요. "
        "아직 처리 전인 요청중 건은 빼고 계산해요. 승인은 이동중·입고완료를 모두 포함해요."
    )

    stock = {}
    for it in data["items"]:
        code = str(it["c"]).strip().upper()
        for camp, (q, _a) in it.get("x", {}).items():
            stock[(camp, code)] = q
    track, weekly, last_wk, stock_hist = build_tracking(rej, lambda camp, code: stock.get((camp, code), 0))

    st.markdown("**거절 품목 사용량 추적 (거절한 캠프 기준)**")
    track["품목"] = track["품목명"].fillna("") + " (" + track["SKU"] + ")"
    camp_order = track.groupby("거절한 캠프")["거절 횟수"].sum().sort_values(ascending=False).index.tolist()
    f1, f2 = st.columns([1, 2])
    sel_camps = f1.multiselect("거절한 캠프", camp_order, key="rej_f_camps", placeholder="전체 (거절 많은 순)")
    item_pool = track[track["거절한 캠프"].isin(sel_camps)] if sel_camps else track
    sel_items = f2.multiselect("품목·SKU", sorted(item_pool["품목"].unique()), key="rej_f_items",
                               placeholder="품목명이나 SKU로 검색")
    if sel_camps:
        track = track[track["거절한 캠프"].isin(sel_camps)]
    if sel_items:
        track = track[track["품목"].isin(sel_items)]
    if track.empty:
        st.caption("조건에 맞는 거절 품목이 없어요.")
        return
    if last_wk is not None:
        st.caption(
            f"사용량 데이터는 {last_wk:%Y-%m-%d} 시작 주까지 있어요. 이후 주는 사용량 엑셀을 올리면 채워져요. "
            f"거절 전 주평균은 최초 거절일 직전 {BEFORE_WEEKS}주 기준이에요."
        )
    track = track.sort_values(["거절 횟수", "거절 수량"], ascending=False)
    st.dataframe(
        track.drop(columns=["품목"]),
        hide_index=True,
        column_config={
            "거절 수량": st.column_config.NumberColumn(format="%,d개"),
            "거절일 재고": st.column_config.NumberColumn(format="%,d개"),
            "재고 기준일": st.column_config.DateColumn(format="MM/DD"),
            "현재 보유": st.column_config.NumberColumn(format="%,d개"),
            "재고 변화": st.column_config.NumberColumn(format="%+,d개"),
            "거절 전 주평균": st.column_config.NumberColumn(format="%.1f개/주"),
            "거절 후 주평균": st.column_config.NumberColumn(format="%.1f개/주"),
            "거절 후 누적 사용": st.column_config.NumberColumn(format="%,d개"),
        },
    )
    st.caption(
        "\"거절 후 데이터 주수\"가 0이면 아직 거절 이후 사용량이 안 올라온 거예요. "
        "보유 재고는 많은데 거절 전·후 사용량이 거의 없다면, 쓰지 않는 재고를 쥐고 거절한 경우일 수 있어요. "
        "거절일 재고는 거절일 당일 또는 그 전 마지막 주간 재고 기록(재고 기준일) 수량이에요."
    )

    _render_weekly_matrix(track.drop(columns=["품목"]), weekly, last_wk, stock_hist)

    st.markdown("**품목별 주간 사용량·재고 그래프**")
    g1, g2, g3 = st.columns([1, 2, 2])
    chart_camps = [c for c in camp_order if c in set(track["거절한 캠프"])]
    pick_camp = g1.selectbox("캠프", chart_camps, key="rej_g_camp")
    camp_rows = track[track["거절한 캠프"] == pick_camp]
    pick_item = g2.selectbox("품목", camp_rows["품목"].tolist(), key="rej_g_item")
    ranges = {f"거절 전 {BEFORE_WEEKS}주~": None, "거절 이후": 0, "최근 3개월": 13, "최근 6개월": 26}
    pick_range = g3.segmented_control("기간", list(ranges), default=f"거절 전 {BEFORE_WEEKS}주~",
                                      key="rej_g_range") or f"거절 전 {BEFORE_WEEKS}주~"
    picked = camp_rows[camp_rows["품목"] == pick_item].iloc[0]
    w0 = week_start_of(picked["최초 거절일"])
    stock_dates = stock_hist[0]
    last_stock_wk = week_start_of(stock_dates[-1] - timedelta(days=1)) if stock_dates else w0
    end = max(last_wk or w0, w0, last_stock_wk)
    n_recent = ranges[pick_range]
    if n_recent is None:  # 최초 거절 주의 8주 전부터
        start = w0 - timedelta(weeks=BEFORE_WEEKS)
    elif n_recent == 0:  # 최초 거절 주부터
        start = w0
    else:  # 마지막 주를 포함해 최근 n주
        start = end - timedelta(weeks=n_recent - 1)
    weeks = [start + timedelta(weeks=i) for i in range((end - start).days // 7 + 1)]
    s = weekly[(weekly["camp"] == picked["거절한 캠프"]) & (weekly["code"] == picked["SKU"])]
    qty_by_week = dict(zip(s["week_start"], s["qty"]))
    chart_df = pd.DataFrame({
        "주": [week_label(w, len({x.year for x in weeks}) > 1) for w in weeks],
        "날짜": [f"{w:%Y-%m-%d}~{w + timedelta(days=6):%m/%d}" for w in weeks],
        "사용량": [qty_by_week.get(w, 0) if last_wk and w <= last_wk else None for w in weeks],
        "구간": ["거절 전" if w < w0 else "거절 후" for w in weeks],
        "주말 재고": [week_end_stock(stock_hist, picked["거절한 캠프"], picked["SKU"], w) for w in weeks],
    })
    layered = _usage_stock_chart(chart_df)
    st.altair_chart(layered, width="stretch")
    st.caption(
        "막대 1개 = 1주(일~토, 35W = 그해 35번째 주 · 사용량 데이터의 해당주와 같은 번호) · 막대 = 주간 사용량 (왼쪽 축), 파란 선 = 주말 재고 (오른쪽 축)"
        + (f" — 재고 기록은 {stock_dates[0]:%m/%d}부터라 그 전 주는 선이 없어요" if stock_dates else "")
        + " · "
        f"{picked['거절한 캠프']}에서 {picked['최초 거절일']}에 처음 거절 (요청한 캠프: {picked['요청한 캠프']}) · "
        f"거절일 재고 {fmt_int(picked['거절일 재고']) if pd.notna(picked['거절일 재고']) else '-'}개 → "
        f"현재 보유 {int(picked['현재 보유']):,}개"
        + (f" · 최근 거절 사유: {picked['최근 거절 사유']}" if picked["최근 거절 사유"] else "")
    )


def _usage_stock_chart(chart_df):
    """주간 사용량 막대(거절 전/후 색 구분, 왼쪽 축) + 주말 재고 선과 점 위 수량(오른쪽 축)."""
    axis = dict(labelFontSize=11, domain=False, ticks=False)
    order = list(chart_df["주"])
    x = alt.X("주:O", sort=order, title=None, axis=alt.Axis(grid=False, labelAngle=-45, labelColor=CHART_MUTED, **axis))
    bars = alt.Chart(chart_df).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
        x=x,
        y=alt.Y("사용량:Q", title=None, axis=alt.Axis(gridColor=CHART_GRID, tickCount=4, labelColor=CHART_MUTED, **axis)),
        color=alt.Color("구간:N", scale=alt.Scale(domain=["거절 전", "거절 후"], range=[CHART_MUTED, ACCENT_2]),
                        legend=alt.Legend(title=None, orient="top", labelColor=CHART_MUTED)),
        tooltip=[alt.Tooltip("주:O"), alt.Tooltip("날짜:N"), alt.Tooltip("구간:N"), alt.Tooltip("사용량:Q", format=",.0f")],
    )
    stock_base = alt.Chart(chart_df.dropna(subset=["주말 재고"])).encode(
        x=x,
        y=alt.Y("주말 재고:Q", title=None, scale=alt.Scale(nice=True, padding=14),
                axis=alt.Axis(orient="right", grid=False, tickCount=4, labelColor=ACCENT, **axis)),
    )
    line = stock_base.mark_line(point=True, color=ACCENT, strokeWidth=2).encode(
        tooltip=[alt.Tooltip("주:O"), alt.Tooltip("날짜:N"), alt.Tooltip("주말 재고:Q", format=",.0f")],
    )
    # 점마다 위에 작게 재고 수량 (선과 같은 y축을 쓰도록 선과 한 레이어로 묶는다)
    labels = stock_base.mark_text(dy=-9, fontSize=10, color=ACCENT).encode(text=alt.Text("주말 재고:Q", format=",.0f"))
    return (
        alt.layer(bars, alt.layer(line, labels))
        .resolve_scale(y="independent")
        .properties(height=240)
        .configure_view(strokeWidth=0)
        .configure(background="transparent")
    )


def _render_weekly_matrix(track, weekly, last_wk, stock_hist):
    """거절 품목별 주차별 사용량·주말 재고 추적표 + 엑셀."""
    matrix, week_labels = build_weekly_matrix(track, weekly, last_wk, stock_hist)
    if matrix.empty:
        return
    st.markdown("**주차별 사용량·재고 추적표 (최초 거절 주부터)**")
    cfg = {
        "최초 거절일": st.column_config.DateColumn(format="YYYY-MM-DD"),
        "거절 수량": st.column_config.NumberColumn(format="%,d"),
        "거절일 재고": st.column_config.NumberColumn(format="%,d"),
        "현재 보유": st.column_config.NumberColumn(format="%,d"),
    }
    for lab in week_labels:
        cfg[f"{lab} 사용"] = st.column_config.NumberColumn(format="%,d")
        cfg[f"{lab} 재고"] = st.column_config.NumberColumn(format="%,d")
    st.dataframe(matrix, hide_index=True, column_config=cfg)
    st.caption(
        "주는 일요일~토요일이고 41W처럼 그해 몇 번째 주인지로 표시해요 (사용량 데이터 해당주와 같은 번호). \"사용\"은 그 주 정비 사용량, \"재고\"는 그 주말 기준 캠프 재고(주간 재고 기록)예요. "
        "최초 거절 전 주는 빈칸이고, 사용량 엑셀이 아직 안 올라온 주는 사용만 빈칸이에요."
    )
    out = io.BytesIO()
    matrix.to_excel(out, index=False, sheet_name="거절 후 주차별 추적")
    st.download_button(
        "엑셀 다운로드",
        out.getvalue(),
        file_name="재고이관_거절후_주차별_사용량_재고.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:",
        key="reject_matrix_download",
    )


TRANSFER_STATUS_LABEL = {"requested": "요청중", "in_transit": "이동중", "completed": "입고완료", "rejected": "거절"}
TRANSFER_STATUS_COLOR = {"입고완료": "#4CAF7A", "이동중": ACCENT, "요청중": CHART_MUTED, "거절": "#E0605A"}
_PERIOD_UNITS = ["일", "주", "월"]


def _kst_date(s):
    return pd.to_datetime(s, utc=True).dt.tz_convert(KST).dt.date


def _period_key(d, unit):
    """일 → 그 날짜, 주 → 그 주 일요일(사용량 주차와 같은 일~토), 월 → 그 달 1일."""
    if unit == "주":
        return week_start_of(d)
    if unit == "월":
        return d.replace(day=1)
    return d


def _period_label(d, unit, with_year=False):
    return f"{d:%Y-%m}" if unit == "월" else (week_label(d, with_year) if unit == "주" else f"{d:%m/%d}")


def _period_range(start, end, unit):
    out, d = [], _period_key(start, unit)
    while d <= end:
        out.append(d)
        if unit == "월":
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            d = d + timedelta(days=7 if unit == "주" else 1)
    return out


def _render_transfer_stats(my_login_camp):
    """재고이관(캠프<>캠프) 건수 추이(일·주·월)와 내역 목록. 필터는 가로 한 줄로.
    캠프 로그인이면 그 캠프가 보내거나 받은 건만 (관리자·물류창고는 전체)."""
    df = list_all_transfer_requests()
    if df.empty:
        st.caption("아직 재고이관 요청이 없어요.")
        return
    df = df.copy()
    if my_login_camp and my_login_camp != "물류창고":
        df = df[(df["from_camp"] == my_login_camp) | (df["to_camp"] == my_login_camp)]
        if df.empty:
            st.caption("우리 캠프가 보내거나 받은 재고이관 요청이 아직 없어요.")
            return
    df["요청일"] = _kst_date(df["requested_at"])
    df["상태"] = df["status"].map(TRANSFER_STATUS_LABEL).fillna(df["status"])
    df["SKU"] = df["item_code"].astype(str).str.strip().str.upper()
    df["품목"] = df["item_name"].fillna("") + " (" + df["SKU"] + ")"

    first, last = min(df["요청일"]), max(df["요청일"])
    camps = sorted(set(df["from_camp"]) | set(df["to_camp"]))
    f1, f2, f3, f4, f5 = st.columns([1.6, 1.6, 1.1, 2.4, 1.6])
    period = f1.date_input("기간 (요청일)", (first, last), min_value=first, max_value=max(last, first),
                           key="trs_period")
    sel_camps = f2.multiselect("캠프", camps, key="trs_camps", placeholder="전체")
    side = f3.selectbox("캠프 기준", ["보냄+받음", "보낸 쪽", "받은 쪽"], key="trs_side",
                        disabled=not sel_camps)
    sel_items = f4.multiselect("품목·SKU", sorted(df["품목"].unique()), key="trs_items",
                               placeholder="품목명이나 SKU로 검색")
    sel_status = f5.multiselect("상태", list(TRANSFER_STATUS_LABEL.values()), key="trs_status", placeholder="전체")

    if isinstance(period, (list, tuple)) and len(period) == 2:
        start, end = period
    else:  # 시작일만 고른 중간 상태
        start = period[0] if isinstance(period, (list, tuple)) and period else first
        end = last
    m = (df["요청일"] >= start) & (df["요청일"] <= end)
    if sel_camps:
        by_from, by_to = df["from_camp"].isin(sel_camps), df["to_camp"].isin(sel_camps)
        m &= by_from if side == "보낸 쪽" else (by_to if side == "받은 쪽" else (by_from | by_to))
    if sel_items:
        m &= df["품목"].isin(sel_items)
    if sel_status:
        m &= df["상태"].isin(sel_status)
    f = df[m]

    n = len(f)
    done, rej = int((f["상태"] == "입고완료").sum()), int((f["상태"] == "거절").sum())
    decided = n - int(f["상태"].isin(["요청중"]).sum())
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("요청 건수", f"{n:,}건")
    k2.metric("입고완료", f"{done:,}건")
    k3.metric("거절", f"{rej:,}건")
    k4.metric("승인율", f"{(decided - rej) / decided * 100:.0f}%" if decided else "-",
              help="처리된 건(이동중·입고완료·거절) 중 승인(이동중·입고완료) 비율")
    recv = pd.to_numeric(f["received_qty"]).fillna(pd.to_numeric(f["qty"]))[f["상태"] == "입고완료"]
    k5.metric("입고 수량", f"{int(recv.sum()):,}개")
    if f.empty:
        st.caption("조건에 맞는 이관 요청이 없어요.")
        return

    hc1, hc2 = st.columns([3, 1])
    hc1.markdown("**재고이관 건수 추이** · 요청일 기준")
    unit = hc2.segmented_control("단위", _PERIOD_UNITS, default="주", key="trs_unit",
                                 label_visibility="collapsed") or "주"
    periods = _period_range(start, end, unit)
    multi_year = len({p.year for p in periods}) > 1
    labels = [_period_label(p, unit, multi_year) for p in periods]
    cnt = f.assign(p=[_period_key(d, unit) for d in f["요청일"]]).groupby(["p", "상태"]).size()
    statuses = [s for s in TRANSFER_STATUS_COLOR if s in set(f["상태"])]
    chart_df = pd.DataFrame(
        [{"기간": _period_label(p, unit, multi_year), "상태": s, "건수": int(cnt.get((p, s), 0))} for p in periods for s in statuses]
    )
    axis = dict(labelFontSize=11, domain=False, ticks=False, labelColor=CHART_MUTED)
    chart = (
        alt.Chart(chart_df)
        .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
        .encode(
            x=alt.X("기간:O", sort=labels, title=None, axis=alt.Axis(grid=False, labelAngle=-45, **axis)),
            y=alt.Y("sum(건수):Q", title=None, axis=alt.Axis(gridColor=CHART_GRID, tickCount=4, **axis)),
            color=alt.Color("상태:N", sort=statuses,
                            scale=alt.Scale(domain=statuses, range=[TRANSFER_STATUS_COLOR[s] for s in statuses]),
                            legend=alt.Legend(title=None, orient="top", labelColor=CHART_MUTED)),
            order=alt.Order("상태:N"),
            tooltip=[alt.Tooltip("기간:O"), alt.Tooltip("상태:N"), alt.Tooltip("건수:Q", format=",d")],
        )
        .properties(height=240)
        .configure_view(strokeWidth=0)
        .configure(background="transparent")
    )
    st.altair_chart(chart, width="stretch")
    if unit == "주":
        st.caption("주는 일요일~토요일이고 49W처럼 그해 몇 번째 주인지로 표시해요 (사용량 데이터 해당주와 같은 번호).")

    st.markdown(f"**재고이관 내역** · {n:,}건 (최신순)")
    approved_on = _kst_date(f["approved_at"])
    received_on = _kst_date(f["received_at"])
    table = pd.DataFrame({
        "요청일": f["요청일"],
        "상태": f["상태"],
        "보내는 캠프": f["from_camp"],
        "받는 캠프": f["to_camp"],
        "품목명": f["item_name"],
        "SKU": f["SKU"],
        "요청 수량": pd.to_numeric(f["requested_qty"]).fillna(pd.to_numeric(f["qty"])),
        "승인 수량": pd.to_numeric(f["qty"]).where(f["상태"] != "거절"),
        "입고 수량": pd.to_numeric(f["received_qty"]).fillna(pd.to_numeric(f["qty"])).where(f["상태"] == "입고완료"),
        "요청자": f["requested_by"],
        "승인·거절자": f["approved_by"],
        "승인·거절일": approved_on,
        "입고일": received_on,
        "입고자": f["received_by"],
        "거절 사유": f["reject_reason"],
    }).sort_values("요청일", ascending=False, kind="stable")
    st.dataframe(
        table,
        hide_index=True,
        column_config={
            "요청일": st.column_config.DateColumn(format="YYYY-MM-DD"),
            "승인·거절일": st.column_config.DateColumn(format="YYYY-MM-DD"),
            "입고일": st.column_config.DateColumn(format="YYYY-MM-DD"),
            "요청 수량": st.column_config.NumberColumn(format="%,d"),
            "승인 수량": st.column_config.NumberColumn(format="%,d"),
            "입고 수량": st.column_config.NumberColumn(format="%,d"),
        },
    )
    out = io.BytesIO()
    table.to_excel(out, index=False, sheet_name="재고이관 내역")
    st.download_button(
        "엑셀 다운로드", out.getvalue(),
        file_name=f"재고이관_내역_{start:%Y%m%d}_{end:%Y%m%d}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:", key="trs_download",
    )


def _incoming_qty_by_sku():
    """{SKU(대문자): 국내 입고 예정 수량} — 검색 결과에 입고 예정을 같이 보여주기 위함."""
    try:
        df = load_purchase_lines()
    except Exception:
        return {}
    df = df[(df["open_qty"] > 0) & df["domestic"] & df["sku"].notna()]
    return df.groupby(df["sku"].str.strip().str.upper())["open_qty"].sum().to_dict()


def _render_incoming(item_code):
    """선택한 품목의 미입고 구매(PO) — 물류창고로 언제 얼마나 들어올지."""
    try:
        inc = incoming_for_sku(item_code)
    except Exception:
        st.caption("구매 입고 예정 정보를 불러오지 못했어요.")
        return
    if inc.empty:
        st.caption(":material/local_shipping: 이 품목은 구매 진행 중인 미입고 PO가 없어요.")
        return
    earliest = inc["expected_on"].min()  # PO 승인일이 아직 없는 줄만 있으면 비어 있다
    st.info(
        f"**구매 입고 예정 {inc['open_qty'].sum():,.0f}개** · PO {inc['po_no'].nunique()}건 · "
        + (f"가장 빠른 예상 입고일 {earliest:%Y-%m-%d}" if pd.notna(earliest) else "예상 입고일 미정")
        + (" (지연 중)" if inc["overdue"].any() else ""),
        icon=":material/local_shipping:",
    )
    table = pd.DataFrame({
        "PO": inc["po_no"],
        "발주일": inc["po_approved_on"].dt.date,
        "발주": inc["qty"],
        "입고": inc["received_qty"],
        "미입고": inc["open_qty"],
        "예상 입고일": inc["expected_on"].dt.date,
        "입고처": inc["destination"],
        "상태": inc["status"],
    })
    st.dataframe(
        table,
        hide_index=True,
        column_config={c: st.column_config.NumberColumn(format="%,d개") for c in ["발주", "입고", "미입고"]},
    )
    st.caption("예상 입고일은 계약 납기가 있으면 그 날짜, 없으면 발주일(PO 승인일) + 3.5개월이에요.")


def _render_my_camp_transfers(data, camp):
    """품목을 검색하지 않아도 내 캠프가 보내거나 받는 이관 요청을 한눈에 본다.
    진행중은 전부, 완료/거절은 최근 30일만."""
    with st.expander(f"📋 {camp} 재고이관 현황 (요청한 건 · 요청받은 건)", icon=":material/list_alt:", expanded=True):
        df = list_transfer_requests_for_camp(camp)
        if df.empty:
            st.caption("최근 30일간 이 캠프와 관련된 이관 요청이 없어요.")
            return

        my_name = st.text_input(
            "내 이름 (승인/거절/입고완료 시 기록)",
            value=st.session_state.get("transfer_my_name", ""),
            key="rebalance_mine_name_input",
        )
        st.session_state["transfer_my_name"] = my_name

        to_approve = df[(df["status"] == "requested") & (df["from_camp"] == camp)]
        to_receive = df[(df["status"] == "in_transit") & (df["to_camp"] == camp)]
        my_waiting = df[(df["status"] == "requested") & (df["to_camp"] == camp)]
        to_send = df[(df["status"] == "in_transit") & (df["from_camp"] == camp)]
        done = df[df["status"].isin(["completed", "rejected"])]

        if not to_approve.empty:
            st.markdown("**요청받은 건 · 승인/거절 필요**")
            for _, r in to_approve.iterrows():
                render_pending_request_row(r, data, my_name, key_prefix="mine_")
        if not to_receive.empty:
            st.markdown("**받을 물건 · 입고 확인 필요**")
            for _, r in to_receive.iterrows():
                render_in_transit_request_row(r, data, my_name, key_prefix="mine_")
        if not my_waiting.empty:
            st.markdown("**내가 요청한 건 · 상대 캠프 승인 대기중**")
            for _, r in my_waiting.iterrows():
                st.caption(
                    f":material/schedule: {r['item_name']} · {r['from_camp']} → {r['to_camp']} · "
                    f"{fmt_transfer_qty(r)} · 요청자: {r['requested_by']} · {fmt_request_timeline(r)}"
                )
        if not to_send.empty:
            st.markdown("**보낼 물건 · 승인됨 (받는 캠프 입고완료 대기)**")
            for _, r in to_send.iterrows():
                st.caption(
                    f":material/local_shipping: {r['item_name']} · {r['from_camp']} → {r['to_camp']} · "
                    f"{fmt_transfer_qty(r)} · 승인자: {r['approved_by']} · {fmt_request_timeline(r)}"
                )
        if to_approve.empty and to_receive.empty and my_waiting.empty and to_send.empty:
            st.caption("지금 진행 중인 이관 요청은 없어요.")

        if not done.empty:
            with st.expander(f"최근 30일 완료/거절 내역 ({len(done)}건)", icon=":material/history:"):
                for _, r in done.iterrows():
                    direction = "보냄" if r["from_camp"] == camp else "받음"
                    dc0, dc1 = st.columns([1, 5])
                    if r["status"] == "completed":
                        dc0.badge(f"입고완료·{direction}", icon=":material/check_circle:", color="green")
                    else:
                        dc0.badge(f"거절·{direction}", icon=":material/cancel:", color="red")
                    reason_suffix = f" · 사유: {r['reject_reason']}" if pd.notna(r.get("reject_reason")) else ""
                    dc1.caption(
                        f"{r['item_name']} · {r['from_camp']} → {r['to_camp']} · {fmt_transfer_qty(r)}"
                        f"{reason_suffix} · {fmt_request_timeline(r)}"
                    )


def render(ctx):
    data = ctx.data
    usage = ctx.usage
    auth = ctx.auth
    my_login_camp = ctx.my_login_camp

    # 하위 화면: 고른 화면만 그린다 (앱 상단 탭과 같은 segmented_control 방식).
    # 거절 분석은 조회 전용이라 관리자 외에 물류팀(물류창고 로그인)에도 보여준다.
    views = {"request": ":material/swap_horiz: 이관 요청·처리", "stats": ":material/bar_chart: 건수·내역"}
    if auth["role"] == "admin" or my_login_camp == "물류창고":
        views["reject"] = ":material/insights: 거절 분석"
    view = st.segmented_control(
        "재고이관 화면", list(views), format_func=views.get, default="request",
        key="rebalance_view", label_visibility="collapsed",
    ) or "request"
    if view == "stats":
        _render_transfer_stats(my_login_camp)
        return
    if view == "reject":
        _render_reject_analysis(data)
        return

    if auth["role"] == "admin":
        with st.expander("진행 중인 전체 재고이관 (요청중·이동중)", icon=":material/list_alt:", expanded=True):
            all_tr_df = list_all_transfer_requests()
            all_requested = all_tr_df[all_tr_df["status"] == "requested"] if not all_tr_df.empty else all_tr_df
            all_in_transit = all_tr_df[all_tr_df["status"] == "in_transit"] if not all_tr_df.empty else all_tr_df

            if all_requested.empty and all_in_transit.empty:
                st.caption("현재 진행 중인 이관 요청이 없어요.")
            else:
                admin_tr_name = st.text_input(
                    "내 이름 (승인/거절/입고완료 시 기록)",
                    value=st.session_state.get("transfer_my_name", ""),
                    key="rebalance_all_name_input",
                )
                st.session_state["transfer_my_name"] = admin_tr_name

                if not all_requested.empty:
                    st.markdown("**요청중**")
                    for _, r in all_requested.iterrows():
                        render_pending_request_row(r, data, admin_tr_name, key_prefix="all_")

                if not all_in_transit.empty:
                    st.markdown("**이동중**")
                    for _, r in all_in_transit.iterrows():
                        render_in_transit_request_row(r, data, admin_tr_name, key_prefix="all_", allow_revert=True)

    if my_login_camp:
        _render_my_camp_transfers(data, my_login_camp)

    st.caption("품목을 선택하면 캠프별 재고 편차를 확인할 수 있어요")
    query = st.text_input("재분배를 검토할 품목명 또는 번호 입력", "", key="rebalance_query")
    selected = None
    if query.strip():
        q = query.strip().lower()
        all_candidates = [it for it in data["items"] if q in it["n"].lower() or q in str(it["c"]).lower()]
        candidates = all_candidates[:15]
        if candidates:
            if len(all_candidates) > len(candidates):
                st.caption(
                    f"검색 결과 {len(all_candidates)}건 중 상위 {len(candidates)}개만 표시했어요. "
                    "검색어를 더 구체적으로 입력하면 찾는 품목이 더 잘 보여요."
                )
            incoming = _incoming_qty_by_sku()

            def _label(it):
                n = incoming.get(str(it["c"]).strip().upper())
                return f"{it['n']} ({it['c']})" + (f" · 입고예정 {n:,.0f}개" if n else "")

            options = {_label(it): it for it in candidates}
            picked_label = st.radio("검색 결과", list(options.keys()), index=0)
            selected = options[picked_label]
        else:
            st.info("일치하는 품목이 없습니다.", icon=":material/search_off:")

    if selected:
        item_usage = get_usage_for_code(usage, selected["c"])
        req_df = list_transfer_requests(selected["c"])
        if not req_df.empty:
            # 승인(이동중) 상태는 아직 실제 재고에서 빠지지 않았지만(입고완료 시에만 차감),
            # 이미 다른 곳으로 나가기로 확정된 수량이라 "가용재고" 계산에서는 미리 빼준다.
            in_transit_out = req_df[req_df["status"] == "in_transit"].groupby("from_camp")["qty"].sum()
        else:
            in_transit_out = pd.Series(dtype=int)

        rows = []
        for camp in data["campsOrder"]:
            pair = selected["x"].get(camp)
            qty = pair[0] if pair else 0
            intransit_qty = int(in_transit_out.get(camp, 0))
            u = item_usage.get(camp) if item_usage else None
            avg = u["avg"] if u else None
            weeks_of_stock = round(qty / avg, 1) if avg and avg > 0 else None
            rows.append(
                {
                    "팀": data["campToTeam"].get(camp, "-"),
                    "캠프": camp,
                    "재고 수량": qty,
                    "가용재고": qty - intransit_qty,  # 재고 수량 - 이동중(승인됐지만 아직 미입고)
                    "이동중재고": intransit_qty,  # 승인되어 이 캠프에서 나가는 중인 수량 (입고완료 전)
                    "주 평균 사용량": avg,  # None(NaN) 또는 숫자
                    "소진 예상(주)": weeks_of_stock,  # None(NaN) 또는 숫자
                }
            )
        df_rows = pd.DataFrame(rows).sort_values("재고 수량", ascending=False)

        # 재분배 제안 (NaN은 항상 False로 비교되므로 안전)
        suggested_transfer = None
        shortages = df_rows[(df_rows["재고 수량"] == 0) & (df_rows["주 평균 사용량"] > 0)]
        if not shortages.empty:
            donors = df_rows[(df_rows["재고 수량"] > 1)]
            donors = donors[donors["소진 예상(주)"].isna() | (donors["소진 예상(주)"] > 4)]
            donors = donors.sort_values("재고 수량", ascending=False)
            if not donors.empty:
                top = donors.iloc[0]
                move_qty = max(1, int(top["재고 수량"] // 2))
                to_camps = ", ".join(shortages["캠프"].head(3).tolist())
                suggested_transfer = {"from": top["캠프"], "to": shortages["캠프"].iloc[0], "qty": move_qty}
                st.warning(
                    f"**{top['캠프']}**에 {fmt_int(top['재고 수량'])}개 보유 중인 반면, **{to_camps}**에는 재고가 없습니다. "
                    f"약 {move_qty}개 이동을 검토해보세요. (최근 사용량 데이터를 반영한 제안)",
                    icon=":material/lightbulb:",
                )
        else:
            with_stock = df_rows[df_rows["재고 수량"] > 0]
            empty = df_rows[df_rows["재고 수량"] == 0]
            if not with_stock.empty and not empty.empty and with_stock.iloc[0]["재고 수량"] >= 2:
                top = with_stock.iloc[0]
                move_qty = max(1, int(top["재고 수량"] // 2))
                to_camps = ", ".join(empty["캠프"].head(3).tolist())
                suggested_transfer = {"from": top["캠프"], "to": empty["캠프"].iloc[0], "qty": move_qty}
                st.warning(
                    f"**{top['캠프']}**에 {fmt_int(top['재고 수량'])}개 보유 중인 반면, **{to_camps}**에는 재고가 없습니다. "
                    f"약 {move_qty}개 이동을 검토해보세요. (사용량 데이터가 없어 재고량만 기준으로 한 참고용 제안)",
                    icon=":material/lightbulb:",
                )

        _render_incoming(selected["c"])

        st.subheader("캠프 간 재고 이관")
        st.caption("요청 → 승인(이동중) → 입고완료 순서로 처리돼요. 실제 재고 수량은 입고완료 시점에 보내는 캠프에서 빠지고 받는 캠프에 더해지며, 승인되면 그 전까지는 \"가용재고\"에서만 미리 제외되어 보입니다.")

        my_name = st.text_input(
            "내 이름", value=st.session_state.get("transfer_my_name", ""), key="transfer_my_name_input"
        )
        st.session_state["transfer_my_name"] = my_name

        item_code = selected["c"]
        with st.form(f"transfer_request_form_{item_code}"):
            # 물류창고·본사도 보내는/받는 쪽으로 고를 수 있게 캠프 목록 끝에 추가한다 (이 둘의 재고는
            # 이 앱의 캠프 재고 데이터에 없어서 "캠프별 재고 현황" 표에는 넣지 않고, 요청 생성용
            # 선택지로만 쓴다 — 가용재고 검증은 승인/입고완료 처리 쪽에서 이 계정들만 건너뛴다).
            camps_order = data["campsOrder"]
            camps_order_with_wh = camps_order + list(NO_STOCK_ACCOUNTS)
            default_from = camps_order.index(suggested_transfer["from"]) if suggested_transfer else 0
            default_to = camps_order.index(suggested_transfer["to"]) if suggested_transfer else min(1, len(camps_order) - 1)
            fc1, fc2, fc3 = st.columns([2, 2, 1])
            with fc1:
                from_camp_sel = st.selectbox("보내는 캠프", camps_order_with_wh, index=default_from)
            with fc2:
                to_camp_sel = st.selectbox("받는 캠프", camps_order_with_wh, index=default_to)
            with fc3:
                qty_sel = st.number_input(
                    "수량", min_value=1, step=1, value=suggested_transfer["qty"] if suggested_transfer else 1
                )
            if st.form_submit_button("이관 요청"):
                if not my_name.strip():
                    st.error("내 이름을 먼저 입력해주세요.", icon=":material/error:")
                elif from_camp_sel == to_camp_sel:
                    st.error("보내는 캠프와 받는 캠프가 같습니다.", icon=":material/error:")
                else:
                    create_transfer_request(
                        item_code, selected["n"], from_camp_sel, to_camp_sel, int(qty_sel), my_name.strip()
                    )
                    st.success("이관 요청을 등록했습니다.", icon=":material/send:")
                    list_transfer_requests.clear()
                    list_all_transfer_requests.clear()
                    st.rerun()

        req_df = list_transfer_requests(item_code)
        if my_login_camp and not req_df.empty:
            # 캠프로 로그인했으면 나와 관련된(보내거나 받는) 요청만 보여준다.
            req_df = req_df[(req_df["from_camp"] == my_login_camp) | (req_df["to_camp"] == my_login_camp)]
        requested_rows = req_df[req_df["status"] == "requested"] if not req_df.empty else req_df
        in_transit_rows = req_df[req_df["status"] == "in_transit"] if not req_df.empty else req_df
        done_rows = req_df[req_df["status"].isin(["completed", "rejected"])] if not req_df.empty else req_df

        if not requested_rows.empty:
            st.markdown("**요청중**")
            for _, r in requested_rows.iterrows():
                if not my_login_camp or r["from_camp"] == my_login_camp:
                    render_pending_request_row(r, data, my_name)
                else:
                    # 내가 승인 주체가 아니라 내가 요청한 쪽(to_camp) — 진행 상황만 보여준다.
                    st.caption(
                        f":material/schedule: {r['item_name']} · {r['from_camp']} → {r['to_camp']} · "
                        f"{fmt_transfer_qty(r)} · 요청자: {r['requested_by']} (상대 캠프 승인 대기중) · "
                        f"{fmt_request_timeline(r)}"
                    )

        if not in_transit_rows.empty:
            st.markdown("**이동중**")
            for _, r in in_transit_rows.iterrows():
                if not my_login_camp or r["to_camp"] == my_login_camp:
                    render_in_transit_request_row(r, data, my_name)
                else:
                    # 내가 입고완료 주체가 아니라 보낸 쪽(from_camp) — 진행 상황만 보여준다.
                    st.caption(
                        f":material/local_shipping: {r['item_name']} · {r['from_camp']} → {r['to_camp']} · "
                        f"{fmt_transfer_qty(r)} · 승인자: {r['approved_by']} (입고 대기중) · "
                        f"{fmt_request_timeline(r)}"
                    )

        if not done_rows.empty and auth["role"] == "admin":
            with st.expander(f"완료/거절 내역 ({len(done_rows)}건)", icon=":material/history:"):
                for _, r in done_rows.iterrows():
                    is_done = r["status"] == "completed"
                    who = r["received_by"] if is_done else r["approved_by"]
                    dc0, dc1 = st.columns([1, 5])
                    if is_done:
                        dc0.badge("입고완료", icon=":material/check_circle:", color="green")
                    else:
                        dc0.badge("거절", icon=":material/cancel:", color="red")
                    reason_suffix = f" · 사유: {r['reject_reason']}" if pd.notna(r.get("reject_reason")) else ""
                    dc1.caption(
                        f"{r['from_camp']} → {r['to_camp']} · {fmt_transfer_qty(r)} · {who}{reason_suffix} · "
                        f"{fmt_request_timeline(r)}"
                    )

        if item_usage:
            weekly_totals = {}
            for camp, u in item_usage.items():
                for y, w, qv in u["w"]:
                    key = (y, w)
                    weekly_totals[key] = weekly_totals.get(key, 0) + qv
            trend = sorted(weekly_totals.items())[-12:]
            if trend:
                trend_df = pd.DataFrame(
                    {"주차": [f"{y}-{w}" for (y, w), _ in trend], "사용량": [v for _, v in trend]}
                )
                st.subheader("전체 캠프 합산 · 최근 12주 사용량 추이")
                st.altair_chart(render_trend_chart(trend_df, "주차", "사용량"), width="stretch")
        else:
            st.caption("이 품목의 사용량 데이터가 아직 없습니다. (재고 수량만으로 비교합니다)")

        st.dataframe(
            df_rows,
            hide_index=True,
            column_config={
                "재고 수량": st.column_config.NumberColumn(format="%,d개"),
                "가용재고": st.column_config.NumberColumn(format="%,d개"),
                "이동중재고": st.column_config.NumberColumn(format="%,d개"),
                "주 평균 사용량": st.column_config.NumberColumn(format="%.1f개/주"),
                "소진 예상(주)": st.column_config.NumberColumn(format="%.1f주"),
            },
        )

"""캠프별 현황 > 과거 재고: 주간 재고 기록(inventory_value_snapshots, source='camp')으로 지난 주
캠프·품목별 재고를 보고 지금과 비교한다. 빅쿼리를 다시 조회하는 게 아니라 앱이 주마다 저장해 둔 값이다
(그 주에 마지막으로 반영된 재고 — app.py가 재고가 바뀔 때마다 이번 주 기록을 덮어쓴다)."""

import io

import pandas as pd
import streamlit as st

from db import get_db_connection

# 태블로가 멈춰(12/1) 숫자가 갱신되지 않은 주. 기록은 있지만 실제로는 12/1 숫자다.
FROZEN_WEEKS = {"2026-W50": "태블로가 멈춘 기간이라 실제로는 12/1 숫자예요."}


@st.cache_data(ttl=300)
def _weeks():
    return get_db_connection().query(
        """
        select period_label, max(snapshot_date) as snapshot_date, count(distinct camp) as camps, sum(qty) as qty
        from inventory_value_snapshots where source = 'camp'
        group by period_label order by period_label desc
        """,
        ttl=0,
    )


@st.cache_data(ttl=300)
def _week_rows(period_label):
    return get_db_connection().query(
        """
        select camp, upper(item_code) as code, max(item_name) as name, sum(qty) as qty, sum(amt) as amt
        from inventory_value_snapshots
        where source = 'camp' and period_label = :p
        group by camp, upper(item_code)
        """,
        params={"p": period_label},
        ttl=0,
    )


def _current_rows(data):
    rows = []
    for it in data["items"]:
        code = (it.get("c") or "").upper()
        if not code:
            continue
        for camp, (q, a) in it.get("x", {}).items():
            if q or a:
                rows.append({"camp": camp, "code": code, "name": it["n"], "qty": q, "amt": a})
    return pd.DataFrame(rows, columns=["camp", "code", "name", "qty", "amt"])


def render_history(ctx):
    weeks = _weeks()
    if weeks.empty:
        st.info("저장된 주간 재고 기록이 없어요.")
        return

    labels = list(weeks["period_label"])
    dates = dict(zip(weeks["period_label"], pd.to_datetime(weeks["snapshot_date"]).dt.strftime("%m/%d")))
    # 맨 위(이번 주)는 지금 재고와 거의 같으니 기본은 지난주.
    c1, c2 = st.columns([1, 2])
    week = c1.selectbox(
        "비교할 주", labels, index=1 if len(labels) > 1 else 0,
        format_func=lambda p: f"{p} ({dates[p]} 기준)", key="hist_week",
    )
    camps_all = list(ctx.data["campsOrder"])
    past = _week_rows(week)
    for c in past["camp"].unique():
        if c not in camps_all:
            camps_all.append(c)  # 지금은 없는 캠프도 과거 기록에는 있을 수 있다
    default = [ctx.my_camp] if ctx.my_camp in camps_all else []
    sel = c2.multiselect("캠프", camps_all, default=default, placeholder="전체 캠프", key="hist_camps")

    st.caption(
        f"{week} 기록은 그 주에 마지막으로 반영된 캠프 재고예요 ({dates[week]} 저장). "
        "금액은 그 시점 단가 기준이에요."
    )
    if week in FROZEN_WEEKS:
        st.warning(FROZEN_WEEKS[week], icon=":material/info:")

    now = _current_rows(ctx.data)
    if sel:
        past = past[past["camp"].isin(sel)]
        now = now[now["camp"].isin(sel)]

    # 캠프별 요약
    p_c = past.groupby("camp")[["qty", "amt"]].sum()
    n_c = now.groupby("camp")[["qty", "amt"]].sum()
    camp_tbl = p_c.join(n_c, how="outer", lsuffix="_p", rsuffix="_n").fillna(0)
    camp_tbl = camp_tbl.reindex([c for c in camps_all if c in camp_tbl.index])
    camp_tbl = pd.DataFrame({
        "캠프": camp_tbl.index,
        f"{week} 수량": camp_tbl["qty_p"].astype(int),
        "지금 수량": camp_tbl["qty_n"].astype(int),
        "수량 차이": (camp_tbl["qty_n"] - camp_tbl["qty_p"]).astype(int),
        f"{week} 금액": camp_tbl["amt_p"],
        "지금 금액": camp_tbl["amt_n"],
    })

    m1, m2, m3 = st.columns(3)
    pq, nq = int(past["qty"].sum()), int(now["qty"].sum())
    m1.metric(f"{week} 재고 수량", f"{pq:,}개")
    m2.metric("지금 재고 수량", f"{nq:,}개", delta=f"{nq - pq:+,}개", delta_color="off")
    m3.metric(f"{week} 재고 금액", f"₩{past['amt'].sum():,.0f}")

    money = st.column_config.NumberColumn(format="₩%,d")
    qty = st.column_config.NumberColumn(format="%,d")
    st.subheader("캠프별")
    st.dataframe(
        camp_tbl, hide_index=True, width="stretch",
        column_config={f"{week} 금액": money, "지금 금액": money,
                       f"{week} 수량": qty, "지금 수량": qty, "수량 차이": qty},
    )

    # 품목별 (선택한 캠프 합계)
    st.subheader("품목별" + (f" · {', '.join(sel)}" if sel and len(sel) <= 3 else " · 선택한 캠프 합계" if sel else " · 전체 캠프 합계"))
    p_i = past.groupby("code").agg(name=("name", "first"), qty=("qty", "sum"))
    n_i = now.groupby("code").agg(name=("name", "first"), qty=("qty", "sum"))
    items = p_i.join(n_i, how="outer", lsuffix="_p", rsuffix="_n")
    items_tbl = pd.DataFrame({
        "품목명": items["name_n"].fillna(items["name_p"]),
        "SKU": items.index,
        f"{week} 수량": items["qty_p"].fillna(0).astype(int),
        "지금 수량": items["qty_n"].fillna(0).astype(int),
    })
    items_tbl["수량 차이"] = items_tbl["지금 수량"] - items_tbl[f"{week} 수량"]

    f1, f2 = st.columns([2, 1])
    q = f1.text_input("품목 검색", placeholder="품목명 또는 SKU", key="hist_q")
    only_changed = f2.toggle("바뀐 품목만", value=True, key="hist_changed")
    view = items_tbl
    if q:
        mask = view["품목명"].str.contains(q, case=False, na=False) | view["SKU"].str.contains(q, case=False, na=False)
        view = view[mask]
    if only_changed:
        view = view[view["수량 차이"] != 0]
    view = view.reindex(view["수량 차이"].abs().sort_values(ascending=False).index)
    st.caption(f"{len(view):,}개 품목 · 차이가 큰 순서")
    st.dataframe(
        view, hide_index=True, width="stretch",
        column_config={f"{week} 수량": qty, "지금 수량": qty, "수량 차이": qty},
    )

    # 엑셀: 캠프 × 품목 상세까지
    p_d = past.set_index(["camp", "code"])[["name", "qty"]]
    n_d = now.groupby(["camp", "code"]).agg(name=("name", "first"), qty=("qty", "sum"))
    detail = p_d.join(n_d, how="outer", lsuffix="_p", rsuffix="_n").reset_index()
    detail = pd.DataFrame({
        "캠프": detail["camp"], "품목명": detail["name_n"].fillna(detail["name_p"]), "SKU": detail["code"],
        f"{week} 수량": detail["qty_p"].fillna(0).astype(int), "지금 수량": detail["qty_n"].fillna(0).astype(int),
    })
    detail["수량 차이"] = detail["지금 수량"] - detail[f"{week} 수량"]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf) as w:
        camp_tbl.to_excel(w, sheet_name="캠프별", index=False)
        items_tbl.to_excel(w, sheet_name="품목별", index=False)
        detail.to_excel(w, sheet_name="캠프x품목", index=False)
    st.download_button("엑셀 다운로드", buf.getvalue(), file_name=f"캠프재고_{week}_비교.xlsx",
                       icon=":material/download:", key="hist_download")

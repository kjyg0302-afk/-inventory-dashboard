"""수요조사 탭 — 관리자가 이슈 부품 수요조사를 요청하고, 캠프가 부품별 정비대기·조사 기간(1주·2주) 예상 사용량을 적는다."""

import io
from datetime import timedelta

import pandas as pd
import streamlit as st

from auth import EXTRA_CAMP_ACCOUNTS, FRANCHISE_ACCOUNT
from chat_notify import send_camp_chat_notification
from demand_survey import (
    as_list, create_survey, delete_survey, get_responses, list_open_surveys_for_camp, list_surveys,
    save_responses, set_survey_camps, set_survey_status, set_survey_weeks, survey_items, survey_weeks,
)
from formatting import CHART_MUTED, KST

STATUS_LABEL = {"open": "진행중", "closed": "마감"}
NUM_COLS = ["정비대기", "예상 사용"]
WEEK_OPTIONS = [1, 2, 3, 4]


def _when(ts):
    return pd.to_datetime(ts, utc=True).tz_convert(KST).strftime("%m/%d %H:%M") if pd.notna(ts) else ""


def _stock_lookup(data):
    """{(캠프, SKU): 현재고}"""
    return {(camp, it["c"]): int(v[0]) for it in data["items"] for camp, v in it.get("x", {}).items() if v}


def _survey_label(r):
    due = f" · 마감 {pd.to_datetime(r['due_date']).strftime('%m/%d')}" if pd.notna(r["due_date"]) else ""
    return (f"[{STATUS_LABEL.get(r['status'], r['status'])}] {r['title']} "
            f"({survey_weeks(r)}주치 · {_when(r['created_at'])} 요청{due})")


# ---------------- 캠프 입력 ----------------

def _render_fill_form(survey, camp, stock, submitted_by, key_prefix):
    sid = int(survey["id"])
    weeks = survey_weeks(survey)
    items = survey_items(survey)
    prev = get_responses(sid, camp)
    prev_by_code = {r["item_code"]: r for r in prev.to_dict("records")}

    if pd.notna(survey.get("note")) and survey.get("note"):
        st.info(survey["note"], icon=":material/campaign:")
    if prev.empty:
        st.caption(":material/pending: 아직 입력하지 않았어요.")
    else:
        last = prev["updated_at"].max()
        st.caption(f":material/check_circle: {_when(last)}에 저장됨 ({prev['submitted_by'].iloc[0] or camp}) · 마감 전까지 고쳐서 다시 저장할 수 있어요.")

    rows = []
    for it in items.to_dict("records"):
        p = prev_by_code.get(it["c"], {})
        rows.append({
            "품목명": it["n"], "SKU": it["c"], "현재고": stock.get((camp, it["c"]), 0),
            "정비대기": int(p.get("wait_qty", 0) or 0), "예상 사용": int(p.get("use_qty", 0) or 0),
            "메모": p.get("memo") or "",
        })
    df = pd.DataFrame(rows)
    # 재고 데이터가 없는 계정(가맹점·본사 등)은 현재고 칸이 의미 없어 뺀다
    has_stock = any(k[0] == camp for k in stock)
    ro_cols = ["품목명", "SKU", "현재고"] if has_stock else ["품목명", "SKU"]
    if not has_stock:
        df = df.drop(columns=["현재고"])
    # 입력 칸이 눈에 띄도록 읽기 전용 칸(품목명·SKU·현재고)을 흐리게 칠한다.
    # (Streamlit은 Styler 색을 수정 불가 칸에만 적용한다)
    styled = df.style.set_properties(
        subset=ro_cols,
        **{"color": CHART_MUTED, "background-color": "rgba(138, 150, 168, 0.10)"},
    )
    st.caption(":material/edit: **✏️ 표시 칸**을 눌러 숫자를 입력한 뒤 아래 **저장**을 눌러 주세요.")
    edited = st.data_editor(
        styled,
        key=f"{key_prefix}_editor_{sid}_{camp}",
        hide_index=True,
        width="stretch",
        disabled=ro_cols,
        column_config={
            "현재고": st.column_config.NumberColumn("현재고(참고)", format="%d", help="앱에 올라온 캠프 재고 (태블로 동기화 기준)"),
            "정비대기": st.column_config.NumberColumn("✏️ 정비대기", min_value=0, step=1, format="%d",
                                                  help="이 부품이 없어서 지금 정비를 못 하고 대기 중인 수량"),
            "예상 사용": st.column_config.NumberColumn(f"✏️ {weeks}주 예상 사용", min_value=0, step=1, format="%d",
                                                   help=f"앞으로 {weeks}주 동안 쓸 것으로 예상되는 총수량"),
            "메모": st.column_config.TextColumn("✏️ 메모", max_chars=200),
        },
    )
    if st.button("저장", type="primary", icon=":material/save:", key=f"{key_prefix}_save_{sid}_{camp}"):
        e = edited.copy()
        for c in NUM_COLS:
            e[c] = pd.to_numeric(e[c], errors="coerce").fillna(0).clip(lower=0).astype(int)
        ok = save_responses(sid, camp, [
            {"item_code": r["SKU"], "wait_qty": r["정비대기"], "use_qty": r["예상 사용"],
             "memo": r["메모"]}
            for r in e.to_dict("records")
        ], submitted_by)
        if ok:
            st.toast("저장했어요.", icon=":material/check_circle:")
            st.rerun()
        else:
            st.error("이미 마감된 조사라 저장하지 못했어요.")


def _render_camp(ctx, camp):
    surveys = list_open_surveys_for_camp(camp)
    if surveys.empty:
        st.info("지금 진행 중인 수요조사가 없어요.", icon=":material/inbox:")
        return
    stock = _stock_lookup(ctx.data)
    st.caption(f"진행 중인 수요조사 {len(surveys)}건 · 부품마다 정비대기와 조사 기간 동안의 예상 사용량을 적고 저장해 주세요.")
    recs = surveys.to_dict("records")
    if len(recs) > 1:
        idx = st.selectbox("조사 선택", range(len(recs)), format_func=lambda i: _survey_label(recs[i]), key="svc_pick")
    else:
        idx = 0
        st.markdown(f"**{recs[0]['title']}** · {survey_weeks(recs[0])}주치 예상 사용량")
    _render_fill_form(recs[idx], camp, stock, camp, "svc")


# ---------------- 관리자 ----------------

def _render_create(ctx):
    data = ctx.data
    item_opts = {f"{it['n']} ({it['c']})": {"c": it["c"], "n": it["n"]} for it in data["items"]}
    camp_opts = list(data["campsOrder"]) + list(EXTRA_CAMP_ACCOUNTS) + [FRANCHISE_ACCOUNT]
    with st.form("svy_new", border=True):
        title = st.text_input("조사 제목 *", placeholder="예: 12월 2주차 B2 컨트롤러·브레이크 수요조사", max_chars=100)
        picked = st.multiselect("대상 부품 *", list(item_opts), placeholder="품목명이나 SKU로 검색")
        camps = st.multiselect("대상 캠프", camp_opts, default=list(data["campsOrder"]) + [FRANCHISE_ACCOUNT],
                               help="기본은 전체 캠프 + 가맹점. 일부만 조사하려면 빼 주세요.")
        c0, c1, c2 = st.columns([1, 1, 2])
        weeks = c0.segmented_control("예상 사용량 기간", WEEK_OPTIONS, default=1, format_func=lambda w: f"{w}주치",
                                     help="캠프가 앞으로 몇 주 동안 쓸 수량을 적을지")
        due = c1.date_input("마감일", value=pd.Timestamp.now(tz=KST).date() + timedelta(days=2))
        notify = c2.checkbox("대상 캠프 구글챗으로 알림 보내기", value=False,
                             help="담당자 웹훅이 등록된 캠프에만 가요.")
        note = st.text_area("요청 내용·안내", height=80, placeholder="예: 정비대기는 이 부품 때문에 멈춰 있는 대수 기준으로 적어 주세요.")
        if st.form_submit_button("수요조사 요청", type="primary", icon=":material/send:"):
            if not title.strip() or not picked or not camps:
                st.warning("제목, 대상 부품, 대상 캠프를 모두 정해 주세요.")
                return
            items = [item_opts[p] for p in picked]
            weeks = weeks or 1
            sid = create_survey(title, note, due, items, camps, "관리자", weeks)
            if notify:
                names = ", ".join(i["n"] for i in items[:5]) + (f" 외 {len(items) - 5}개" if len(items) > 5 else "")
                for c in camps:
                    send_camp_chat_notification(
                        c, f"📝 부품 수요조사 요청\n{title.strip()} · 마감 {due:%m/%d}\n대상: {names}\n"
                           f"앱의 '수요조사' 메뉴에서 정비대기·{weeks}주 예상 사용량을 입력해 주세요.")
            st.session_state["svy_goto"] = sid  # 다음 실행에서 결과 화면으로 (위젯 생성 전에 바꿔야 함)
            st.toast("수요조사를 요청했어요.", icon=":material/check_circle:")
            st.rerun()


def _result_frames(survey, data):
    sid = int(survey["id"])
    use_col = f"{survey_weeks(survey)}주 예상"
    items = survey_items(survey)
    camps = as_list(survey["camps"])
    resp = get_responses(sid)
    stock = _stock_lookup(data)
    names = dict(zip(items["c"], items["n"]))

    detail = []
    for r in resp.to_dict("records"):
        cur = stock.get((r["camp"], r["item_code"]), 0)
        detail.append({
            "캠프": r["camp"], "품목명": names.get(r["item_code"], ""), "SKU": r["item_code"],
            "정비대기": int(r["wait_qty"]), use_col: int(r["use_qty"]),
            "현재고": cur, "부족": max(0, int(r["wait_qty"]) + int(r["use_qty"]) - cur), "메모": r["memo"] or "", "입력": r["submitted_by"] or "",
            "입력시각": _when(r["updated_at"]),
        })
    detail = pd.DataFrame(detail, columns=["캠프", "품목명", "SKU", "정비대기", use_col, "현재고",
                                           "부족", "메모", "입력", "입력시각"])
    if not detail.empty:
        item_order = {c: i for i, c in enumerate(items["c"])}
        camp_order = {c: i for i, c in enumerate(camps)}
        detail = (detail.assign(_i=detail["SKU"].map(item_order), _c=detail["캠프"].map(camp_order))
                  .sort_values(["_i", "_c"]).drop(columns=["_i", "_c"]))
    responded = [c for c in camps if c in set(resp["camp"])] if not resp.empty else []
    missing = [c for c in camps if c not in responded]
    return items, camps, detail, responded, missing


def _summary(items, detail, camps, data, use_col):
    stock = _stock_lookup(data)
    rows = []
    for it in items.to_dict("records"):
        d = detail[detail["SKU"] == it["c"]]
        rows.append({
            "품목명": it["n"], "SKU": it["c"], "응답 캠프": len(d),
            "정비대기": int(d["정비대기"].sum()), use_col: int(d[use_col].sum()),
            "대상 캠프 재고": sum(stock.get((c, it["c"]), 0) for c in camps),
            "부족": int(d["부족"].sum()),
        })
    return pd.DataFrame(rows)


def _render_result(ctx):
    surveys = list_surveys()
    if surveys.empty:
        st.info("아직 만든 수요조사가 없어요. '새 조사 만들기'에서 요청해 주세요.", icon=":material/inbox:")
        return
    recs = {int(r["id"]): r for r in surveys.to_dict("records")}
    ids = list(recs)
    if st.session_state.get("svy_pick") not in ids:
        st.session_state["svy_pick"] = ids[0]
    sid = st.selectbox("수요조사", ids, format_func=lambda i: _survey_label(recs[i]), key="svy_pick")
    survey = recs[sid]
    items, camps, detail, responded, missing = _result_frames(survey, ctx.data)

    m = st.columns(4)
    m[0].metric("대상 부품", f"{len(items)}개")
    m[1].metric("응답 캠프", f"{len(responded)} / {len(camps)}")
    m[2].metric("정비대기 합계", f"{int(detail['정비대기'].sum()):,}")
    m[3].metric("부족 합계", f"{int(detail['부족'].sum()):,}")
    if missing:
        st.caption(":material/pending: 미응답: " + ", ".join(missing))

    summary = _summary(items, detail, camps, ctx.data, f"{survey_weeks(survey)}주 예상")
    st.markdown("**품목별 합계**")
    st.dataframe(summary, hide_index=True, width="stretch")
    st.caption(f"부족 = 캠프별로 (정비대기 + {survey_weeks(survey)}주 예상 − 현재고)가 0보다 큰 만큼을 더한 값 (가맹점은 재고 데이터가 없어 현재고 0으로 계산). "
               "현재고는 앱의 캠프 재고(태블로 동기화 기준)라, 동기화가 늦으면 실제와 다를 수 있어요.")

    st.markdown("**캠프별 응답**")
    f1, f2 = st.columns(2)
    f_camps = f1.multiselect("캠프", responded, key="svy_f_camps", placeholder="전체")
    f_items = f2.multiselect("품목", list(items["n"]), key="svy_f_items", placeholder="전체")
    view = detail
    if f_camps:
        view = view[view["캠프"].isin(f_camps)]
    if f_items:
        view = view[view["품목명"].isin(f_items)]
    st.dataframe(view, hide_index=True, width="stretch")

    buf = io.BytesIO()
    with pd.ExcelWriter(buf) as w:
        summary.to_excel(w, sheet_name="품목별 합계", index=False)
        detail.to_excel(w, sheet_name="캠프별 응답", index=False)
        pd.DataFrame({"미응답 캠프": missing}).to_excel(w, sheet_name="미응답", index=False)
    st.download_button("엑셀 다운로드", buf.getvalue(), file_name=f"수요조사_{survey['title']}.xlsx",
                       icon=":material/download:", key="svy_download")

    with st.expander("캠프 대신 입력하기", icon=":material/edit_note:"):
        if survey["status"] != "open":
            st.caption("마감된 조사예요. 고치려면 아래에서 다시 열어 주세요.")
        else:
            camp = st.selectbox("캠프", camps, key="svy_proxy_camp")
            _render_fill_form(survey, camp, _stock_lookup(ctx.data), "관리자", "svy_proxy")

    with st.expander("조사 관리 (마감·다시 열기·삭제)", icon=":material/settings:"):
        c1, c2 = st.columns(2)
        if survey["status"] == "open":
            if c1.button("마감하기", icon=":material/lock:", key="svy_close"):
                set_survey_status(sid, "closed")
                st.rerun()
        elif c1.button("다시 열기", icon=":material/lock_open:", key="svy_reopen"):
            set_survey_status(sid, "open")
            st.rerun()
        sure = c2.checkbox("응답까지 전부 삭제할게요", key="svy_del_sure")
        cur_w = survey_weeks(survey)
        w1, w2 = st.columns([2, 1], vertical_alignment="bottom")
        new_w = w1.segmented_control("예상 사용량 기간 바꾸기", WEEK_OPTIONS, default=cur_w,
                                     format_func=lambda w: f"{w}주치", key=f"svy_weeks_{sid}")
        if w2.button("기간 저장", icon=":material/save:", key="svy_weeks_save", disabled=not new_w or new_w == cur_w):
            set_survey_weeks(sid, new_w)
            st.rerun()
        if not detail.empty:
            st.caption("이미 들어온 응답 수량은 그대로 두고 기간 이름만 바뀌어요. 캠프에 다시 확인을 부탁해 주세요.")
        all_camps = list(ctx.data["campsOrder"]) + list(EXTRA_CAMP_ACCOUNTS) + [FRANCHISE_ACCOUNT]
        all_camps += [c for c in camps if c not in all_camps]
        t1, t2 = st.columns([2, 1], vertical_alignment="bottom")
        new_camps = t1.multiselect("대상 캠프 바꾸기", all_camps, default=camps, key=f"svy_camps_{sid}")
        if t2.button("대상 저장", icon=":material/save:", key="svy_camps_save",
                     disabled=not new_camps or set(new_camps) == set(camps)):
            set_survey_camps(sid, new_camps)
            st.rerun()
        if c2.button("삭제", icon=":material/delete:", disabled=not sure, key="svy_delete"):
            delete_survey(sid)
            st.session_state.pop("svy_pick", None)
            st.rerun()


def render(ctx):
    auth = ctx.auth
    if auth["role"] != "admin":
        if ctx.my_login_camp == "물류창고":
            st.info("수요조사는 캠프가 입력하는 화면이에요.", icon=":material/info:")
            return
        _render_camp(ctx, ctx.my_login_camp)
        return

    goto = st.session_state.pop("svy_goto", None)
    if goto is not None:
        st.session_state["svy_admin_view"] = "result"
        st.session_state["svy_pick"] = goto
    st.session_state.setdefault("svy_admin_view", "result")
    views = {"result": ":material/table_view: 결과 보기", "new": ":material/add_circle: 새 조사 만들기"}
    view = st.segmented_control("수요조사 화면", list(views), format_func=views.get,
                                key="svy_admin_view", label_visibility="collapsed") or "result"
    if view == "new":
        _render_create(ctx)
    else:
        _render_result(ctx)

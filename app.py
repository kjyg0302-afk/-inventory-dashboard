"""
지바이크 SCM 대시보드 (Streamlit)
- 태블로에서 받은 재고 엑셀(피벗 형식)과, scm_data.db에서 export_weekly_usage.py로
  뽑은 주단위 사용량 JSON(또는 사용량 엑셀)을 업로드하면 대시보드가 채워집니다.
- 업로드한 데이터는 Supabase(Postgres) DB에 저장되어, 다시 접속하는 모든 사람에게
  그대로 보입니다. 앱이 잠들었다 깨어나거나 재배포되어도 DB에 저장된 데이터는
  유지됩니다. (연결 설정은 .streamlit/secrets.toml.example, schema.sql 참고)
"""

import json

import pandas as pd
import streamlit as st

from formatting import fmt_request_timeline, fmt_transfer_qty
from parsing import (
    parse_inventory_excel,
    parse_usage_excel,
)
from auth import (
    EXTRA_CAMP_ACCOUNTS,
    FRANCHISE_ACCOUNT,
    verify_password,
    list_camp_credential_names,
    get_camp_password_hash,
    set_camp_password,
)
from context import TabContext
import tabs.overview
import tabs.camps
import tabs.items
import tabs.rebalance
import tabs.usage_amount
import tabs.category
import tabs.forecast
import tabs.total
import tabs.purchase
import tabs.inbound
import tabs.inspection
import tabs.procurement
import tabs.warehouse
import tabs.survey
from tabs import ideas as ideas_tab
from rendering import (
    render_pending_request_row,
    render_in_transit_request_row,
    render_pending_warehouse_order_row,
    render_incoming_warehouse_order_row,
)
from purchase_orders import list_pending_warehouse_orders, list_incoming_warehouse_orders_for_camp
from snapshots import current_inventory_period, save_inventory_value_snapshot, build_camp_value_snapshot_rows
from transfers import (
    list_pending_transfer_requests_for_camp,
    list_outgoing_transit_requests_for_camp,
    list_incoming_transit_requests_for_camp,
    list_my_requested_awaiting_approval,
    list_my_recently_rejected,
)
from usage_data import ingest_raw_usage, refresh_usage_summary, save_usage_facts
from app_data import (
    load_shared,
    save_data,
    backup_data_before_overwrite,
    load_camp_tab_permissions,
    save_camp_tab_permissions,
    load_warehouse_tab_permissions,
    save_warehouse_tab_permissions,
)
from boxhero import apply_boxhero_names_to_inventory, apply_boxhero_names_to_usage
from chat_notify import load_camp_chat_webhooks, save_camp_chat_webhook, delete_camp_chat_webhook

st.set_page_config(page_title="지바이크 SCM 대시보드", layout="wide")

st.markdown(
    """
    <style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    header[data-testid="stHeader"] {background: transparent;}
    .block-container {padding-top: 2rem; padding-bottom: 3rem; max-width: 1300px;}
    </style>
    """,
    unsafe_allow_html=True,
)

# 탭 키 -> 라벨. 관리자는 전체를 보고, 캠프/물류창고 로그인은 허용된 탭만 본다
# (기본값은 재고이관 2개 — load_camp_tab_permissions 참고).
TAB_DEFS = [
    ("overview", ":material/dashboard: 개요"),
    ("camps", ":material/location_on: 캠프별 현황"),
    ("items", ":material/search: 품목 검색"),
    ("rebalance", ":material/sync_alt: 재고이관(캠프<>캠프)"),
    ("survey", ":material/assignment: 수요조사"),
    ("usage_amount", ":material/payments: 월별 사용 금액"),
    ("category", ":material/category: 카테고리별 현황"),
    ("forecast", ":material/query_stats: FORECAST"),
    ("warehouse", ":material/warehouse: 창고 현황"),
    ("purchase", ":material/local_shipping: 재고이관(창고<>캠프)"),
    ("procurement", ":material/shopping_cart: 구매·PO 관리"),
    ("inbound", ":material/move_to_inbox: 미입고 현황"),
    ("inspection", ":material/fact_check: 입고검사"),
    ("total", ":material/inventory: 지바이크 전체 재고"),
    ("ideas", ":material/lightbulb: 개발 아이디어"),
]
ideas_tab.MENU_LABELS = [label for key, label in TAB_DEFS if key != "ideas"]





# ---------------- 로그인 ----------------
# 개인별 계정이 아니라, 캠프 하나당 비밀번호 하나를 공유하는 가벼운 방식. 관리자는 별도
# 마스터 비밀번호(secrets.toml)로 로그인해서 캠프 제한 없이 전체를 보고 캠프 비밀번호도 관리한다.

def render_login():
    st.markdown(
        """
        <div style="display:flex;align-items:center;gap:14px;margin:48px 0 28px;">
            <div style="width:42px;height:42px;border-radius:50%;flex-shrink:0;
                        background:linear-gradient(135deg, #6FA0FF, #4A6FE0);
                        box-shadow:0 4px 16px rgba(74,111,224,0.45);
                        display:flex;align-items:center;justify-content:center;">
                <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="white"
                     stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>
                    <polyline points="3.27 6.96 12 12.01 20.73 6.96"/>
                    <line x1="12" y1="22.08" x2="12" y2="12"/>
                </svg>
            </div>
            <div style="font-size:21px;font-weight:700;letter-spacing:-0.01em;">지바이크 SCM 대시보드</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    login_mode = st.radio(
        "로그인 방식", ["캠프로 로그인", "물류창고로 로그인", "가맹점으로 로그인", "관리자로 로그인"], horizontal=True
    )
    with st.form("login_form"):
        if login_mode == "캠프로 로그인":
            camps = [c for c in list_camp_credential_names() if c not in ("물류창고", FRANCHISE_ACCOUNT)]
            camp = st.selectbox("캠프", camps) if camps else None
            pin = st.text_input("비밀번호", type="password")
            submitted = st.form_submit_button("로그인", type="primary", icon=":material/login:")
            if submitted:
                if not camps:
                    st.error("등록된 캠프 계정이 없어요. 관리자에게 문의해주세요.", icon=":material/error:")
                elif verify_password(pin, get_camp_password_hash(camp)):
                    st.session_state["auth"] = {"role": "camp", "camp": camp}
                    st.rerun()
                else:
                    st.error("비밀번호가 올바르지 않습니다.", icon=":material/error:")
        elif login_mode == "물류창고로 로그인":
            pin = st.text_input("비밀번호", type="password")
            submitted = st.form_submit_button("로그인", type="primary", icon=":material/login:")
            if submitted:
                if verify_password(pin, get_camp_password_hash("물류창고")):
                    st.session_state["auth"] = {"role": "camp", "camp": "물류창고"}
                    st.rerun()
                else:
                    st.error("비밀번호가 올바르지 않습니다.", icon=":material/error:")
        elif login_mode == "가맹점으로 로그인":
            pin = st.text_input("비밀번호", type="password")
            submitted = st.form_submit_button("로그인", type="primary", icon=":material/login:")
            if submitted:
                pw_hash = get_camp_password_hash(FRANCHISE_ACCOUNT)
                if pw_hash and verify_password(pin, pw_hash):
                    st.session_state["auth"] = {"role": "camp", "camp": FRANCHISE_ACCOUNT}
                    st.rerun()
                else:
                    st.error("비밀번호가 올바르지 않습니다.", icon=":material/error:")
        else:
            admin_pw = st.text_input("관리자 비밀번호", type="password")
            submitted = st.form_submit_button("로그인", type="primary", icon=":material/login:")
            if submitted:
                try:
                    correct = st.secrets["admin"]["password"]
                except Exception:
                    correct = None
                if correct and admin_pw == correct:
                    st.session_state["auth"] = {"role": "admin", "camp": None}
                    st.rerun()
                else:
                    st.error("비밀번호가 올바르지 않습니다.", icon=":material/error:")


if not st.session_state.get("auth"):
    render_login()
    st.stop()


# ---------------- 세션 상태 로드 ----------------

# 서버 전체가 사본 하나를 같이 쓴다 (app_data.load_shared 참고).
data = load_shared("inventory")
usage = load_shared("usage")


# ---------------- 헤더 ----------------

col_title, col_upload1, col_upload2 = st.columns([3, 1, 1])
with col_title:
    st.markdown(
        """
        <div style="display:flex;align-items:center;gap:14px;margin-bottom:2px;">
            <div style="width:42px;height:42px;border-radius:50%;flex-shrink:0;
                        background:linear-gradient(135deg, #6FA0FF, #4A6FE0);
                        box-shadow:0 4px 16px rgba(74,111,224,0.45);
                        display:flex;align-items:center;justify-content:center;">
                <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="white"
                     stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>
                    <polyline points="3.27 6.96 12 12.01 20.73 6.96"/>
                    <line x1="12" y1="22.08" x2="12" y2="12"/>
                </svg>
            </div>
            <div style="font-size:21px;font-weight:700;letter-spacing:-0.01em;">지바이크 SCM 대시보드</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    updated = data["updatedAt"][:16].replace("T", " ") if data else "-"
    if st.session_state["auth"].get("camp") != FRANCHISE_ACCOUNT:
        st.caption(f"전 캠프 재고 데이터 · 마지막 업데이트 {updated}")

BIGQUERY_STALE_HOURS = 24


def _render_bigquery_freshness(updated_at):
    """빅쿼리 반영 시각 안내. PC 자동 반영(06:30·12:30·18:30)이 하루 넘게 멈췄으면 경고한다
    — 회사 계정 로그인 만료나 PC 꺼짐을 앱에서도 알아챌 수 있게."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    kst = ZoneInfo("Asia/Seoul")
    try:
        ts = datetime.fromisoformat(updated_at)  # PC(한국 시각)에서 찍은 시각
        ts = ts.astimezone(kst) if ts.tzinfo else ts.replace(tzinfo=kst)
    except (TypeError, ValueError):
        st.caption(":material/database: 캠프 재고는 빅쿼리(정비 DB) 기준이에요.")
        return
    hours = (datetime.now(kst) - ts).total_seconds() / 3600
    label = ts.strftime("%m/%d %H:%M")
    if hours > BIGQUERY_STALE_HOURS:
        st.warning(
            f"캠프 재고가 {int(hours // 24)}일 넘게 반영되지 않았어요 (마지막 {label}). "
            "PC 자동 반영이 멈췄을 수 있어요 — 회사 계정 로그인 만료 또는 PC 꺼짐.",
            icon=":material/schedule:",
        )
    else:
        st.caption(f":material/database: 캠프 재고는 빅쿼리(정비 DB) 기준 · 마지막 반영 {label}")


# 가맹점 계정(외부)은 수요조사만 쓰므로 데이터 갱신 버튼·기준 안내를 숨긴다.
_is_franchise = st.session_state["auth"].get("camp") == FRANCHISE_ACCOUNT
if not _is_franchise:
    with col_upload1:
        inv_file = st.file_uploader("재고 엑셀로 갱신", type=["xlsx", "xls"], key="inv_upload")
        # file_uploader는 업로드된 파일을 계속 들고 있어서, 다른 상호작용으로 스크립트가
        # 재실행될 때마다 이 블록이 다시 돌지 않도록 이미 처리한 파일인지 확인한다.
        if inv_file is not None and st.session_state.get("_inv_file_id") != inv_file.file_id:
            try:
                parsed = parse_inventory_excel(inv_file)
                parsed = apply_boxhero_names_to_inventory(parsed)
                backup_data_before_overwrite("inventory", "재고 엑셀 업로드")
                save_data("inventory", parsed)
                data = parsed
                st.session_state["_inv_file_id"] = inv_file.file_id
                st.success(f"업데이트 완료 · 품목 {len(parsed['items']):,}개 · 캠프 {len(parsed['campsOrder'])}곳", icon=":material/check_circle:")
            except Exception as e:
                st.error(f"파일을 읽는 중 문제가 발생했습니다: {e}", icon=":material/error:")

        # 태블로 동기화 버튼은 없앴다 (2026-12-14): 태블로 원천(레드시프트)이 12/1 종료돼 누르면 옛 숫자로
        # 덮어쓴다. 캠프 재고는 빅쿼리(정비 DB)에서 PC 스크립트로 받는다 — scripts/sync_bigquery_inventory.py.
        # 배포된 앱 서버에서는 빅쿼리에 접속할 수 없다 (외부 호스팅 앱에는 서비스 계정 키를 발급하지 않는 사내 정책).
        if data and data.get("source") == "bigquery":
            _render_bigquery_freshness(data["updatedAt"])

    with col_upload2:
        usage_file = st.file_uploader(
            "사용량 데이터 갱신 (엑셀 또는 JSON)", type=["xlsx", "xls", "json"], key="usage_upload"
        )
        if usage_file is not None and st.session_state.get("_usage_file_id") != usage_file.file_id:
            try:
                report = None
                with st.spinner("사용량 데이터를 처리하는 중이에요... (대용량 엑셀은 시간이 걸릴 수 있어요)"):
                    if usage_file.name.lower().endswith(".json"):
                        parsed_usage = json.load(usage_file)
                        if "items" not in parsed_usage:
                            raise ValueError("사용량 JSON 형식이 올바르지 않습니다.")
                        parsed_usage, _ = apply_boxhero_names_to_usage(parsed_usage)
                        backup_data_before_overwrite("usage", "사용량 데이터 업로드")
                        save_data("usage", parsed_usage)
                    else:
                        preview_cols = set(pd.read_excel(usage_file, nrows=0).columns)
                        usage_file.seek(0)
                        if {"상태", "수량", "부품계"} <= preview_cols:
                            # 정비 원본: 날짜 단위로 로우데이터 교체 → 주간 합계·요약 재계산
                            uploader = (st.session_state.get("auth") or {}).get("camp") or "관리자"
                            report = ingest_raw_usage(usage_file, usage_file.name, uploader, usage_file.size)
                            parsed_usage = report["summary"]
                        else:
                            # 예전 태블로 피벗 양식: 주 단위 합계만 교체하고 요약은 DB 전체로 재계산
                            facts_df = parse_usage_excel(usage_file).pop("facts")
                            _, facts_df = apply_boxhero_names_to_usage({}, facts_df)
                            save_usage_facts(facts_df)
                            parsed_usage = refresh_usage_summary("사용량 데이터 업로드 (태블로 양식)")
                usage = parsed_usage
                st.session_state["_usage_file_id"] = usage_file.file_id
                if report:
                    st.success(
                        f"사용량 반영 완료 · 정비완료 {report['date_min']} ~ {report['date_max']} · "
                        f"{report['dates_replaced']}일치 {report['rows_saved']:,}행 교체",
                        icon=":material/check_circle:",
                    )
                    if report["skipped"]:
                        st.warning(
                            "기존보다 건수가 크게 적어서 교체하지 않은 날짜: "
                            + ", ".join(f"{s['date']}({s['new']}건, 기존 {s['existing']}건)" for s in report["skipped"]),
                            icon=":material/warning:",
                        )
                else:
                    st.success(f"사용량 갱신 완료 · 부품 {len(parsed_usage['items']):,}종", icon=":material/check_circle:")
            except Exception as e:
                st.error(f"사용량 파일을 읽는 중 문제가 발생했습니다: {e}", icon=":material/error:")

if usage and usage.get("weekRange") and not _is_franchise:
    wr = usage["weekRange"]
    st.info(f"사용량 데이터 기준: {wr['from'][0]}-{wr['from'][1]}주 ~ {wr['to'][0]}-{wr['to'][1]}주 ({wr['count']}주)", icon=":material/insights:")

st.divider()

if not data:
    st.warning("아직 업로드된 재고 데이터가 없어요. 위에서 재고 엑셀을 업로드해주세요.", icon=":material/upload_file:")
    st.stop()


# ---------------- 로그인 상태 / 내 캠프 알림 ----------------

_login_accounts = data["campsOrder"] + EXTRA_CAMP_ACCOUNTS + ["물류창고", FRANCHISE_ACCOUNT]

auth = st.session_state["auth"]
# 캠프로 로그인했을 때만 실제 소속 캠프로 제한한다. 관리자는 "캠프로 보기(my_camp)"를
# 선택해도 탭 안의 이관 요청 목록 자체는 전부 보이는 게 맞아서 필터링하지 않는다.
my_login_camp = auth["camp"] if auth["role"] == "camp" else None
col_auth1, col_auth2 = st.columns([4, 1])
with col_auth1:
    if auth["role"] == "camp":
        st.caption(f":material/lock: **{auth['camp']}**로 로그인됨")
        my_camp = auth["camp"]
    else:
        st.caption(":material/lock: **관리자**로 로그인됨")
        admin_view_camp = st.selectbox(
            "캠프/창고로 보기 (알림 확인용)", ["선택 안 함"] + _login_accounts, key="admin_view_camp"
        )
        my_camp = admin_view_camp if admin_view_camp != "선택 안 함" else None
with col_auth2:
    if st.button("로그아웃", icon=":material/logout:"):
        del st.session_state["auth"]
        st.rerun()

if my_camp == "물류창고":
    try:
        pending_df = list_pending_warehouse_orders()
    except Exception:
        pending_df = pd.DataFrame()
    if not pending_df.empty:
        st.warning(
            f"**물류창고** 앞으로 승인 대기 중인 발주 요청이 **{len(pending_df)}건** 있어요. "
            "아래에서 바로 승인/거절할 수 있어요.",
            icon=":material/notifications_active:",
        )
        my_name_banner = st.text_input(
            "내 이름", value=st.session_state.get("transfer_my_name", ""), key="banner_my_name_input"
        )
        st.session_state["transfer_my_name"] = my_name_banner
        for _, r in pending_df.iterrows():
            render_pending_warehouse_order_row(r, my_name_banner, key_prefix="banner_")
elif my_camp:
    try:
        pending_out_df = list_pending_transfer_requests_for_camp(my_camp)
        outgoing_transit_df = list_outgoing_transit_requests_for_camp(my_camp)
        incoming_transit_df = list_incoming_transit_requests_for_camp(my_camp)
        incoming_wh_df = list_incoming_warehouse_orders_for_camp(my_camp)
        my_awaiting_df = list_my_requested_awaiting_approval(my_camp)
        my_rejected_df = list_my_recently_rejected(my_camp)
    except Exception:
        pending_out_df = pd.DataFrame()
        outgoing_transit_df = pd.DataFrame()
        incoming_transit_df = pd.DataFrame()
        incoming_wh_df = pd.DataFrame()
        my_awaiting_df = pd.DataFrame()
        my_rejected_df = pd.DataFrame()

    actionable_n = len(pending_out_df) + len(incoming_transit_df) + len(incoming_wh_df)
    if (
        actionable_n > 0
        or not my_awaiting_df.empty
        or not outgoing_transit_df.empty
        or not my_rejected_df.empty
    ):
        if actionable_n > 0:
            st.warning(
                f"**{my_camp}** 앞으로 처리할 요청이 **{actionable_n}건** 있어요. "
                "아래에서 바로 처리할 수 있어요.",
                icon=":material/notifications_active:",
            )
        my_name_banner = st.text_input(
            "내 이름", value=st.session_state.get("transfer_my_name", ""), key="banner_my_name_input"
        )
        st.session_state["transfer_my_name"] = my_name_banner

        if not pending_out_df.empty:
            st.markdown("**승인 대기중 (내가 보내는 쪽, 캠프 간 이관)**")
            for _, r in pending_out_df.iterrows():
                render_pending_request_row(r, data, my_name_banner, key_prefix="banner_")

        if not outgoing_transit_df.empty:
            st.markdown("**📤 발송해야 할 물건 (승인됨 · 받는 캠프가 입고완료 누르면 사라져요)**")
            for _, r in outgoing_transit_df.iterrows():
                st.caption(
                    f":material/local_shipping: {r['item_name']} · {fmt_transfer_qty(r)} → **{r['to_camp']}** "
                    f"(승인자: {r['approved_by']}) · {fmt_request_timeline(r)}"
                )

        if not incoming_transit_df.empty:
            st.markdown("**입고 확인 필요 (캠프 간 이관)**")
            for _, r in incoming_transit_df.iterrows():
                render_in_transit_request_row(r, data, my_name_banner, key_prefix="banner_")

        if not incoming_wh_df.empty:
            st.markdown("**입고/검수 확인 필요 (물류창고 발주)**")
            for _, r in incoming_wh_df.iterrows():
                render_incoming_warehouse_order_row(r, data, my_name_banner, key_prefix="banner_")

        if not my_awaiting_df.empty:
            st.markdown("**내 요청 · 상대 캠프 승인 대기중** (정보용, 상대가 승인해야 진행돼요)")
            for _, r in my_awaiting_df.iterrows():
                st.caption(
                    f":material/schedule: {r['item_name']} · {r['from_camp']} → {r['to_camp']} · "
                    f"{fmt_transfer_qty(r)} · {fmt_request_timeline(r)}"
                )

        if not my_rejected_df.empty:
            st.markdown("**내 요청 · 최근 7일 거절됨**")
            for _, r in my_rejected_df.iterrows():
                reason = r["reject_reason"] if pd.notna(r.get("reject_reason")) else "미기재"
                st.caption(
                    f":material/cancel: {r['item_name']} · {r['from_camp']} → {r['to_camp']} · "
                    f"{fmt_transfer_qty(r)} · 거절자: {r['approved_by']} · 사유: {reason} · {fmt_request_timeline(r)}"
                )

if auth["role"] == "admin":
    with st.expander("🔑 캠프/창고 비밀번호 관리 (관리자 전용)"):
        pw_camp = st.selectbox("캠프/창고 선택", _login_accounts, key="admin_pw_camp")
        new_pw = st.text_input("새 비밀번호", type="password", key="admin_pw_new")
        if st.button("비밀번호 설정", key="admin_pw_set_btn"):
            if new_pw.strip():
                set_camp_password(pw_camp, new_pw.strip())
                st.success(f"{pw_camp} 비밀번호를 설정했습니다.", icon=":material/check_circle:")
            else:
                st.error("비밀번호를 입력해주세요.", icon=":material/error:")

    with st.expander("💬 캠프별 구글챗 알림 웹훅 관리 (관리자 전용)"):
        st.caption(
            "캠프/물류창고마다 담당자 전용 구글챗 공간(스페이스)을 만들고 웹훅 URL을 등록하면, "
            "재고이관 요청/승인/거절/입고완료 시점마다 그 담당자에게 알림이 가요. "
            "비워두면 그 캠프는 알림을 받지 않아요."
        )
        current_webhooks = load_camp_chat_webhooks()
        wh_camp = st.selectbox("캠프/창고 선택", _login_accounts, key="admin_webhook_camp")
        wh_url = st.text_input(
            "웹훅 URL", value=current_webhooks.get(wh_camp, ""), key=f"admin_webhook_url_{wh_camp}"
        )
        wcol1, wcol2 = st.columns(2)
        if wcol1.button("저장", key="admin_webhook_save_btn"):
            if wh_url.strip():
                save_camp_chat_webhook(wh_camp, wh_url.strip())
                st.success(f"{wh_camp} 웹훅을 저장했습니다.", icon=":material/check_circle:")
                load_camp_chat_webhooks.clear()
                st.rerun()
            else:
                st.error("웹훅 URL을 입력해주세요.", icon=":material/error:")
        if wcol2.button("삭제", key="admin_webhook_delete_btn"):
            delete_camp_chat_webhook(wh_camp)
            st.success(f"{wh_camp} 웹훅을 삭제했습니다.", icon=":material/check_circle:")
            load_camp_chat_webhooks.clear()
            st.rerun()
        if current_webhooks:
            st.caption(f"현재 등록된 캠프: {', '.join(sorted(current_webhooks.keys()))}")

    with st.expander("🔐 캠프 화면(탭) 권한 관리 (관리자 전용)"):
        st.caption("물류창고를 제외한 일반 캠프로 로그인했을 때 보이는 탭을 선택하세요. 관리자는 항상 전체를 봐요.")
        current_tab_perms = load_camp_tab_permissions()
        new_tab_perms = []
        for key, label in TAB_DEFS:
            display_label = label.split(": ", 1)[-1]
            checked = st.checkbox(
                display_label, value=(key in current_tab_perms), key=f"tabperm_{key}"
            )
            if checked:
                new_tab_perms.append(key)
        if st.button("캠프 탭 권한 저장", key="save_tab_perms_btn"):
            if not new_tab_perms:
                st.error("최소 1개는 선택해야 해요.", icon=":material/error:")
            else:
                save_camp_tab_permissions(new_tab_perms)
                st.success("캠프 탭 권한을 저장했습니다.", icon=":material/check_circle:")
                load_camp_tab_permissions.clear()
                st.rerun()

    with st.expander("🏭 물류창고 화면(탭) 권한 관리 (관리자 전용)"):
        st.caption("물류창고 계정으로 로그인했을 때 보이는 탭을 따로 선택하세요 (일반 캠프와 별개).")
        current_wh_perms = load_warehouse_tab_permissions()
        new_wh_perms = []
        for key, label in TAB_DEFS:
            display_label = label.split(": ", 1)[-1]
            checked = st.checkbox(
                display_label, value=(key in current_wh_perms), key=f"whtabperm_{key}"
            )
            if checked:
                new_wh_perms.append(key)
        if st.button("물류창고 탭 권한 저장", key="save_wh_tab_perms_btn"):
            if not new_wh_perms:
                st.error("최소 1개는 선택해야 해요.", icon=":material/error:")
            else:
                save_warehouse_tab_permissions(new_wh_perms)
                st.success("물류창고 탭 권한을 저장했습니다.", icon=":material/check_circle:")
                load_warehouse_tab_permissions.clear()
                st.rerun()

st.divider()


# ---------------- 파생 데이터 계산 ----------------

def compute_camp_totals(data):
    totals = {c: {"qty": 0, "amt": 0} for c in data["campsOrder"]}
    for it in data["items"]:
        for camp, (q, a) in it["x"].items():
            if camp in totals:
                totals[camp]["qty"] += q
                totals[camp]["amt"] += a
    rows = []
    for c in data["campsOrder"]:
        rows.append({"캠프": c, "팀": data["campToTeam"].get(c, "-"), "재고 수량": totals[c]["qty"], "재고 금액": totals[c]["amt"]})
    return pd.DataFrame(rows)


camp_df = compute_camp_totals(data)
team_df = camp_df.groupby("팀", as_index=False)[["재고 수량", "재고 금액"]].sum().sort_values("재고 금액", ascending=False)
grand_qty = sum(it["q"] for it in data["items"])
grand_amt = sum(it["a"] for it in data["items"])
zero_camps = int((camp_df["재고 수량"] == 0).sum())

@st.cache_resource
def _saved_snapshot_keys():
    """서버 전체에서 이미 저장한 (주, 재고 지문). 예전엔 접속(세션)마다 수천 행을 다시 써서
    클라우드의 약한 CPU를 수십 초씩 붙잡았다 (2026-11-04 앱 로딩 멈춤의 원인 중 하나)."""
    return set()


_snap_key = (current_inventory_period()[2], len(data["items"]), grand_qty, grand_amt)
if _snap_key not in _saved_snapshot_keys():
    try:
        save_inventory_value_snapshot("camp", build_camp_value_snapshot_rows(data))
        _saved_snapshot_keys().add(_snap_key)
    except Exception:
        pass  # 스냅샷 저장 실패해도 화면 표시는 계속 진행

ctx = TabContext(
    data=data,
    usage=usage,
    auth=auth,
    my_camp=my_camp,
    my_login_camp=my_login_camp,
    camp_df=camp_df,
    team_df=team_df,
    grand_qty=grand_qty,
    grand_amt=grand_amt,
    zero_camps=zero_camps,
)


# ---------------- 탭(화면 전환) ----------------
# 관리자는 전체 메뉴를 보고, 캠프/물류창고 로그인은 관리자가 허용한 메뉴만 본다 (기본값은
# 재고이관 2개). st.tabs() 대신 st.segmented_control()을 써서, 지금 선택된 화면이 뭔지
# 코드에서 직접 알 수 있게 하고 그 화면 코드만 실행한다 — 관리자를 포함해 누구든 안 보이는
# 화면의 코드(DB 조회 등)는 아예 돌지 않아서, 메뉴가 늘어나도 반응속도가 나빠지지 않는다.

if auth["role"] == "admin":
    _visible_tab_keys = [k for k, _ in TAB_DEFS]
elif auth["camp"] == "물류창고":
    _visible_tab_keys = load_warehouse_tab_permissions()
elif auth["camp"] == FRANCHISE_ACCOUNT:
    _visible_tab_keys = ["survey"]  # 가맹점은 우선 수요조사만
else:
    _visible_tab_keys = load_camp_tab_permissions()
    # 수요조사는 캠프가 직접 입력해야 하는 화면이라 메뉴 권한과 상관없이 항상 보여 준다.
    if "survey" not in _visible_tab_keys:
        _visible_tab_keys = [*_visible_tab_keys, "survey"]

_visible_tab_defs = [d for d in TAB_DEFS if d[0] in _visible_tab_keys]
if not _visible_tab_defs:
    _visible_tab_defs = TAB_DEFS  # 안전장치: 권한이 비어있으면 전체를 보여준다

_label_to_key = {label: key for key, label in _visible_tab_defs}
_key_to_label = {key: label for key, label in _visible_tab_defs}
_valid_labels = [label for _, label in _visible_tab_defs]

# 권한이 바뀌어 지금 선택된 메뉴가 더 이상 보이는 목록에 없으면(예: 관리자->캠프 재로그인),
# 위젯 상태를 지워서 첫 번째 메뉴로 안전하게 되돌아가게 한다.
if st.session_state.get("nav_control") not in _valid_labels:
    st.session_state.pop("nav_control", None)

_picked_label = st.segmented_control(
    "메뉴",
    _valid_labels,
    default=_valid_labels[0],
    key="nav_control",
    label_visibility="collapsed",
)
active_key = _label_to_key[_picked_label] if _picked_label else _label_to_key[_valid_labels[0]]
st.divider()

_TAB_RENDERERS = {
    "overview": tabs.overview.render,
    "camps": tabs.camps.render,
    "items": tabs.items.render,
    "rebalance": tabs.rebalance.render,
    "usage_amount": tabs.usage_amount.render,
    "category": tabs.category.render,
    "forecast": tabs.forecast.render,
    "total": tabs.total.render,
    "purchase": tabs.purchase.render,
    "procurement": tabs.procurement.render,
    "inbound": tabs.inbound.render,
    "inspection": tabs.inspection.render,
    "warehouse": tabs.warehouse.render,
    "survey": tabs.survey.render,
    "ideas": ideas_tab.render,
}
# 탭마다 다른 key의 컨테이너에 그린다. Streamlit은 새 화면이 다 그려질 때까지 같은 자리의 이전 내용을
# 흐리게 남겨 두는데, 컨테이너가 바뀌면 이전 탭 내용(예: 개요 그래프)이 바로 사라진다.
with st.container(key=f"tab_body_{active_key}"):
    _TAB_RENDERERS[active_key](ctx)

st.divider()
if not _is_franchise:
    st.caption("업로드한 데이터는 이 앱에 접속하는 모든 사람에게 공유됩니다. 재고 엑셀/사용량 JSON을 다시 올리면 바로 반영돼요.")
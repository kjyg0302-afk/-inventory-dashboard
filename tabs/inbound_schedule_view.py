"""미입고 현황 > 입고 예정 — PI(선적) 단위 입고 예정을 보고, 들어오면 '입고 확인'으로 넘긴다.
PI 등록·예정일 변경·삭제·입고 확인 취소는 관리자만, 입고 확인은 관리자와 물류창고가 한다."""

import re
from datetime import datetime

import pandas as pd
import streamlit as st

from formatting import KST
from inbound_schedule import (
    PAY_STATUSES, STATUS_LABEL, add_schedule_rows, confirm_receipt, delete_pi, list_schedule, match_pi_rows,
    parse_pi_excel, undo_receipt, update_pi,
)
from procurement import load_purchase_lines

QTY = st.column_config.NumberColumn(format="%,d개")
NO_LINK = "(PO 줄 연결 안 함)"


def _today():
    return datetime.now(KST).date()


def _line_label(r):
    return f"{r['line_no']} · {r['item_name']} · {r['mfr_pn'] or '-'} ({r['qty']:,.0f}개)"


def _render_summary(sched, today):
    open_ = sched[sched["status"] == "scheduled"]
    late = open_[open_["eta_on"].dt.date < today]
    soon = open_[(open_["eta_on"].dt.date >= today) & (open_["eta_on"].dt.date <= today + pd.Timedelta(days=14))]
    k1, k2, k3 = st.columns(3)
    k1.metric("입고 예정", f"{len(open_):,}줄 · {open_['qty'].sum():,.0f}개", border=True)
    k2.metric("2주 안에 들어올 예정", f"{len(soon):,}줄 · {soon['qty'].sum():,.0f}개", border=True)
    k3.metric("예정일 지났는데 입고 확인 전", f"{len(late):,}줄", border=True)

    g = sched.groupby("pi_no", sort=False).agg(
        PO=("po_no", lambda s: ", ".join(sorted(set(s.dropna())))),
        지급=("pay_status", lambda s: ", ".join(sorted(set(s.dropna())))),
        예정일=("eta_on", "min"),
        줄=("id", "size"),
        수량=("qty", "sum"),
        입고확인=("status", lambda s: int((s == "received").sum())),
    ).reset_index().rename(columns={"pi_no": "PI"})
    g["진행"] = g.apply(lambda r: "입고 완료" if r["입고확인"] == r["줄"] else
                        (f"{r['입고확인']}/{r['줄']}줄 확인" if r["입고확인"] else "입고 예정"), axis=1)
    g["예정일"] = g["예정일"].dt.date
    st.markdown("**PI별 입고 예정**")
    st.dataframe(g[["PI", "PO", "지급", "예정일", "줄", "수량", "진행"]], hide_index=True, width="stretch",
                 column_config={"수량": QTY})


def _render_list(sched, can_confirm, is_admin, today):
    st.markdown("**품목별 입고 예정**")
    f1, f2, f3 = st.columns([2, 2, 1], vertical_alignment="bottom")
    pis = list(dict.fromkeys(sched["pi_no"]))
    f_pi = f1.multiselect("PI", pis, key="isch_f_pi", placeholder="전체")
    q = f2.text_input("검색 (SKU · 품명 · 제조사 PN)", key="isch_q").strip().lower()
    state = f3.segmented_control("상태", ["scheduled", "received"], format_func=STATUS_LABEL.get,
                                 default="scheduled", key="isch_state") or "scheduled"
    sel = sched[sched["status"] == state]
    if f_pi:
        sel = sel[sel["pi_no"].isin(f_pi)]
    if q:
        hay = (sel["sku"].fillna("") + " " + sel["item_name"].fillna("") + " " + sel["mfr_pn"].fillna("")).str.lower()
        sel = sel[hay.str.contains(q, regex=False)]
    if sel.empty:
        st.caption("조건에 맞는 줄이 없어요.")
        return

    t = pd.DataFrame({
        "선택": False, "id": sel["id"].values, "PI": sel["pi_no"].values, "예정일": sel["eta_on"].dt.date.values,
        "지급": sel["pay_status"].values, "PO": sel["po_no"].values, "관리번호": sel["line_no"].values,
        "SKU": sel["sku"].values, "제조사 PN": sel["mfr_pn"].values, "품명": sel["item_name"].values,
        "예정 수량": sel["qty"].values,
    })
    if state == "scheduled":
        t["입고 수량"] = sel["qty"].values
        t["예정일 지남"] = (sel["eta_on"].dt.date < today).values
    else:
        t["입고 수량"] = sel["received_qty"].values
        t["입고일"] = sel["received_on"].dt.date.values
        t["확인자"] = sel["received_by"].values
    t["메모"] = sel["note"].fillna("").values

    editable = can_confirm if state == "scheduled" else is_admin
    disabled = [c for c in t.columns if c not in (("선택", "입고 수량") if state == "scheduled" else ("선택",))]
    edited = st.data_editor(
        # 보이는 줄이 바뀌면(필터·입고 확인 후) 체크 상태가 엉뚱한 줄에 남지 않도록 줄 목록으로 key를 만든다
        t, key=f"isch_editor_{state}_{abs(hash(tuple(t['id'])))}", hide_index=True, width="stretch", disabled=disabled if editable else True,
        column_order=[c for c in t.columns if c != "id" and (editable or c != "선택")],
        column_config={
            "선택": st.column_config.CheckboxColumn("✏️ 선택", width="small"),
            "예정 수량": QTY,
            "입고 수량": st.column_config.NumberColumn("✏️ 입고 수량" if state == "scheduled" and editable else "입고 수량",
                                                   min_value=0, step=1, format="%,d개"),
        },
    )
    picked = edited[edited["선택"]]
    st.caption(f"{len(sel):,}줄 · {sel['qty'].sum():,.0f}개")
    if not editable:
        return

    if state == "scheduled":
        c1, c2, c3 = st.columns([1, 1, 1], vertical_alignment="bottom")
        rec_on = c1.date_input("입고일", value=today, key="isch_rec_on")
        who = c2.text_input("확인자", value=st.session_state.get("transfer_my_name", ""), key="isch_who",
                            placeholder="이름")
        if c3.button(f"선택한 {len(picked)}줄 입고 확인", type="primary", icon=":material/inventory:",
                     disabled=picked.empty, key="isch_confirm"):
            if not who.strip():
                st.warning("확인자 이름을 적어 주세요.")
                return
            st.session_state["transfer_my_name"] = who.strip()
            n = confirm_receipt([(int(r["id"]), float(r["입고 수량"] or 0)) for r in picked.to_dict("records")],
                                rec_on, who.strip())
            load_purchase_lines.clear()
            st.toast(f"{n}줄 입고 확인했어요. 미입고 현황에도 반영돼요.", icon=":material/check_circle:")
            st.rerun()
        st.caption("들어온 품목을 선택(✏️)하고 입고일·확인자를 적어 입고 확인하면, 그 수량만큼 입고 기록이 남아 "
                   "미입고에서 빠져요. 일부만 들어왔으면 입고 수량을 고쳐서 확인해 주세요.")
    else:
        if st.button(f"선택한 {len(picked)}줄 입고 확인 취소", icon=":material/undo:", disabled=picked.empty,
                     key="isch_undo"):
            undo_receipt([int(i) for i in picked["id"]])
            load_purchase_lines.clear()
            st.toast("입고 확인을 취소했어요. 다시 입고 예정으로 돌아갔어요.", icon=":material/undo:")
            st.rerun()


def _render_register(lines):
    files = st.file_uploader("PI 엑셀 (여러 개 가능)", type=["xlsx"], accept_multiple_files=True, key="isch_files")
    existing = set(st.session_state.get("_isch_existing_pis", []))
    for i, f in enumerate(files or []):
        try:
            pi_no, po_no, rows = parse_pi_excel(f)
        except Exception as e:
            st.error(f"{f.name}: 읽지 못했어요 ({e})")
            continue
        # 파일 이름에 분할 번호까지 붙은 PI 번호(예: SP2026-GBKR101501-2)가 있으면 그걸 쓴다
        m = re.search(r"SP\d{4}-[A-Z]+\d+(?:-\d+)?", f.name)
        if m and (not pi_no or len(m.group(0)) > len(pi_no)):
            pi_no = m.group(0)
        with st.container(border=True):
            st.markdown(f"**{f.name}**")
            c1, c2, c3, c4 = st.columns([2, 1, 1, 1])
            pi_no = c1.text_input("PI 번호", value=pi_no or "", key=f"isch_pi_{i}")
            po_no = c2.text_input("PO 번호", value=po_no or "", key=f"isch_po_{i}")
            paid_guess = "지급 완료" if ("지급完" in f.name or "지급완료" in f.name) else "지급 예정"
            pay = c3.selectbox("지급", PAY_STATUSES, index=PAY_STATUSES.index(paid_guess), key=f"isch_pay_{i}")
            eta = c4.date_input("입고 예정일", value=None, key=f"isch_eta_{i}")
            matched, po_lines = match_pi_rows(po_no, rows, lines)
            if po_lines.empty:
                st.warning(f"앱에 {po_no or '(빈 PO)'} PO 줄이 없어요. PO 번호를 확인해 주세요.")
                continue
            options = [NO_LINK] + [_line_label(r) for r in po_lines.to_dict("records")]
            id_by_label = {_line_label(r): r["id"] for r in po_lines.to_dict("records")}
            label_by_id = {v: k for k, v in id_by_label.items()}
            view = pd.DataFrame({
                "제조사 PN(PI)": matched["mfr_pn"], "설명(PI)": matched["desc"], "PI 수량": matched["qty"],
                "PO 줄": [label_by_id.get(x, NO_LINK) if pd.notna(x) else NO_LINK for x in matched["line_id"]],
            })
            n_un = int((view["PO 줄"] == NO_LINK).sum())
            if n_un:
                st.warning(f"제조사 PN이 PO와 달라 자동으로 못 붙인 줄이 {n_un}개 있어요. 'PO 줄'에서 직접 골라 주세요.")
            ed = st.data_editor(
                view, key=f"isch_match_{i}", hide_index=True, width="stretch",
                disabled=["제조사 PN(PI)", "설명(PI)", "PI 수량"],
                column_config={"PO 줄": st.column_config.SelectboxColumn("✏️ PO 줄", options=options, required=True),
                               "PI 수량": QTY},
            )
            st.caption(f"{len(view)}줄 · {view['PI 수량'].sum():,.0f}개")
            if st.button("입고 예정으로 등록", type="primary", icon=":material/add:", key=f"isch_save_{i}"):
                if not pi_no.strip() or eta is None:
                    st.warning("PI 번호와 입고 예정일을 정해 주세요.")
                elif pi_no.strip() in existing:
                    st.warning(f"{pi_no} 은(는) 이미 등록돼 있어요. 다시 올리려면 아래 'PI 관리'에서 먼저 지워 주세요.")
                else:
                    recs = []
                    for r, lab in zip(matched.to_dict("records"), ed["PO 줄"]):
                        lid = id_by_label.get(lab)
                        name = po_lines.set_index("id").loc[lid, "item_name"] if lid else r["desc"]
                        recs.append({"pi_no": pi_no.strip(), "po_no": po_no.strip(), "line_id": lid,
                                     "mfr_pn": r["mfr_pn"], "item_name": name, "qty": r["qty"], "eta_on": eta,
                                     "pay_status": pay})
                    add_schedule_rows(recs, "관리자")
                    st.toast(f"{pi_no} {len(recs)}줄을 입고 예정으로 등록했어요.", icon=":material/check_circle:")
                    st.rerun()


def _render_manage(sched):
    pis = list(dict.fromkeys(sched["pi_no"]))
    if not pis:
        st.caption("등록된 PI가 없어요.")
        return
    pi = st.selectbox("PI", pis, key="isch_m_pi")
    cur = sched[(sched["pi_no"] == pi) & (sched["status"] == "scheduled")]
    if cur.empty:
        st.caption("이 PI는 모두 입고 확인됐어요.")
        return
    c1, c2, c3 = st.columns([1, 1, 1], vertical_alignment="bottom")
    eta = c1.date_input("입고 예정일", value=cur["eta_on"].min().date() if cur["eta_on"].notna().any() else None,
                        key=f"isch_m_eta_{pi}")
    pay0 = cur["pay_status"].dropna().iloc[0] if cur["pay_status"].notna().any() else PAY_STATUSES[1]
    pay = c2.selectbox("지급", PAY_STATUSES, index=PAY_STATUSES.index(pay0) if pay0 in PAY_STATUSES else 1,
                       key=f"isch_m_pay_{pi}")
    if c3.button("저장", icon=":material/save:", key="isch_m_save"):
        update_pi(pi, eta_on=eta, pay_status=pay)
        load_purchase_lines.clear()
        st.toast("바꿨어요.", icon=":material/check_circle:")
        st.rerun()
    st.caption(f"입고 확인 전 {len(cur)}줄에 적용돼요.")
    d1, d2 = st.columns([1, 1], vertical_alignment="bottom")
    sure = d1.checkbox("입고 확인 전 줄을 모두 지울게요", key=f"isch_m_sure_{pi}")
    if d2.button("PI 삭제", icon=":material/delete:", disabled=not sure, key="isch_m_del"):
        n = delete_pi(pi)
        load_purchase_lines.clear()
        st.toast(f"{n}줄을 지웠어요.", icon=":material/delete:")
        st.rerun()


def render_schedule(ctx):
    is_admin = ctx.auth["role"] == "admin"
    can_confirm = is_admin or ctx.my_login_camp == "물류창고"
    today = _today()
    try:
        sched = list_schedule()
    except Exception:
        st.info("입고 예정 표가 아직 준비되지 않았어요.", icon=":material/info:")
        return
    st.session_state["_isch_existing_pis"] = list(set(sched["pi_no"]))

    if sched.empty:
        st.info("등록된 입고 예정이 없어요." + (" 아래 'PI 등록'에서 PI 엑셀을 올려 주세요." if is_admin else ""),
                icon=":material/inbox:")
    else:
        _render_summary(sched, today)
        _render_list(sched, can_confirm, is_admin, today)

    if is_admin:
        lines = load_purchase_lines()
        with st.expander("PI 등록 (엑셀 업로드)", icon=":material/upload_file:", expanded=sched.empty):
            _render_register(lines)
        with st.expander("PI 관리 (예정일·지급 상태 바꾸기, 삭제)", icon=":material/settings:"):
            _render_manage(sched)

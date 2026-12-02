"""개발 아이디어 탭 — 아이디어·개선 요청·버그를 남기고 진행 상태를 본다. 상태·답변 수정은 관리자만."""

import html

import pandas as pd
import streamlit as st

from formatting import KST
from dev_ideas import (
    CATEGORIES, OPEN_STATUSES, PRIORITIES, STATUSES,
    create_idea, delete_idea, ideas_xlsx, list_ideas, update_idea, vote_idea,
)

STATUS_COLOR = {"접수": "gray", "검토중": "blue", "진행중": "orange", "완료": "green", "보류": "red"}
PRIORITY_ICON = {"높음": ":material/keyboard_double_arrow_up:", "보통": ":material/remove:", "낮음": ":material/keyboard_double_arrow_down:"}
SORTS = ["최신순", "공감 많은 순", "우선순위 순"]
N_KEY = "idea_form_n"  # 등록할 때마다 1씩 올려 입력칸을 새로 비운다


def _when(ts):
    return pd.to_datetime(ts, utc=True).tz_convert(KST).strftime("%Y-%m-%d %H:%M") if pd.notna(ts) else ""


# 앱 메뉴 이름 목록 — app.py가 TAB_DEFS로 채워 준다 (여기서 app을 import하면 앱 전체가 다시 실행됨)
MENU_LABELS: list[str] = []


def _related_options():
    return [label.split(": ", 1)[-1] for label in MENU_LABELS] + ["새 화면", "기타"]


def _render_form(ctx):
    n = st.session_state.get(N_KEY, 0)
    with st.form(f"idea_new_{n}", clear_on_submit=False, border=True):
        st.markdown("**새 아이디어 남기기**")
        title = st.text_input("제목 *", placeholder="예: 미입고 현황에 입고 예정일 순 정렬 추가", max_chars=120)
        c1, c2, c3 = st.columns(3)
        category = c1.selectbox("구분", CATEGORIES)
        options = _related_options()
        related = c2.selectbox("관련 화면", options, index=None, placeholder="선택 (없으면 비워두기)")
        priority = c3.selectbox("우선순위", PRIORITIES, index=1)
        body = st.text_area(
            "내용", height=140,
            placeholder="무엇이 불편한지 / 어떻게 되면 좋을지 / 어디서 봤는지(화면·품목·숫자)를 적어 주세요.",
        )
        default_author = ctx.auth.get("camp") or ("관리자" if ctx.auth.get("role") == "admin" else "")
        author = st.text_input("작성자", value=default_author, help="이름을 같이 적어 주면 확인할 때 좋아요. 예: 대구캠프 홍길동")
        if st.form_submit_button("등록", type="primary", icon=":material/send:"):
            if not title.strip():
                st.warning("제목을 적어 주세요.")
                return
            create_idea(title, body, category, priority, related, author)
            st.session_state[N_KEY] = n + 1
            st.toast("등록했어요. 고마워요!", icon=":material/check_circle:")
            st.rerun()


def _render_admin(row):
    rid = int(row.id)
    c1, c2 = st.columns(2)
    status = c1.selectbox("상태", STATUSES, index=STATUSES.index(row.status), key=f"idea_st_{rid}")
    priority = c2.selectbox("우선순위", PRIORITIES, index=PRIORITIES.index(row.priority), key=f"idea_pr_{rid}")
    note = st.text_area("답변·진행 메모", value=row.admin_note or "", key=f"idea_note_{rid}", height=80)
    b1, b2 = st.columns([1, 1])
    if b1.button("저장", key=f"idea_save_{rid}", type="primary", icon=":material/save:"):
        update_idea(rid, status=status, priority=priority, admin_note=note.strip() or None)
        st.toast("저장했어요.", icon=":material/check:")
        st.rerun()
    if b2.button("삭제", key=f"idea_del_{rid}", icon=":material/delete:"):
        st.session_state[f"idea_confirm_{rid}"] = True
    if st.session_state.get(f"idea_confirm_{rid}"):
        st.warning("정말 지울까요? 되돌릴 수 없어요.")
        y, nn = st.columns(2)
        if y.button("네, 지울게요", key=f"idea_yes_{rid}"):
            delete_idea(rid)
            st.session_state.pop(f"idea_confirm_{rid}", None)
            st.rerun()
        if nn.button("취소", key=f"idea_no_{rid}"):
            st.session_state.pop(f"idea_confirm_{rid}", None)
            st.rerun()


def _render_card(row, is_admin):
    rid = int(row.id)
    color = STATUS_COLOR.get(row.status, "gray")
    head = (f":{color}-badge[{row.status}] {PRIORITY_ICON.get(row.priority, '')} **{row.title}**"
            f"  ·  :gray[{row.category}{' · ' + row.related if row.related else ''} · 공감 {int(row.votes)}]")
    with st.expander(head, expanded=False):
        meta = f"#{rid} · {row.author or '작성자 없음'} · {_when(row.created_at)}"
        if pd.notna(row.done_at):
            meta += f" · 완료 {_when(row.done_at)}"
        st.caption(meta)
        if row.body:
            st.markdown(html.escape(row.body).replace("\n", "  \n"))
        if row.admin_note:
            st.info(row.admin_note, icon=":material/reply:")
        voted = st.session_state.setdefault("idea_voted", set())
        if st.button(f"공감 {int(row.votes)}", key=f"idea_vote_{rid}", icon=":material/thumb_up:",
                     disabled=rid in voted, help="나도 필요해요"):
            vote_idea(rid)
            voted.add(rid)
            st.rerun()
        if is_admin:
            st.divider()
            _render_admin(row)


def render(ctx):
    is_admin = ctx.auth.get("role") == "admin"
    st.subheader(":material/lightbulb: 개발 아이디어·개선 요청")
    st.caption("앱에 바라는 기능, 불편한 점, 이상한 숫자를 남겨 주세요. 진행 상태와 답변은 여기서 확인할 수 있어요.")

    df = list_ideas()

    counts = df["status"].value_counts() if not df.empty else pd.Series(dtype=int)
    cols = st.columns(len(STATUSES) + 1)
    cols[0].metric("전체", f"{len(df):,}")
    for col, s in zip(cols[1:], STATUSES):
        col.metric(s, f"{int(counts.get(s, 0)):,}")

    with st.expander("새 아이디어 남기기", icon=":material/add_circle:", expanded=df.empty):
        _render_form(ctx)

    if df.empty:
        st.info("아직 남겨진 아이디어가 없어요. 첫 번째로 남겨 주세요!")
        return

    f1, f2, f3, f4 = st.columns([1.4, 1, 1.4, 1])
    status_sel = f1.multiselect("상태", STATUSES, default=OPEN_STATUSES, key="idea_f_status")
    cat_sel = f2.selectbox("구분", ["전체"] + CATEGORIES, key="idea_f_cat")
    query = f3.text_input("검색", placeholder="제목·내용·작성자", key="idea_f_q").strip().lower()
    sort = f4.selectbox("정렬", SORTS, key="idea_f_sort")

    view = df.copy()
    if status_sel:
        view = view[view["status"].isin(status_sel)]
    if cat_sel != "전체":
        view = view[view["category"] == cat_sel]
    if query:
        hay = (view["title"].fillna("") + " " + view["body"].fillna("") + " " + view["author"].fillna("")).str.lower()
        view = view[hay.str.contains(query, regex=False)]
    if sort == "공감 많은 순":
        view = view.sort_values(["votes", "created_at"], ascending=[False, False])
    elif sort == "우선순위 순":
        view = view.assign(_p=view["priority"].map({p: i for i, p in enumerate(PRIORITIES)})) \
                   .sort_values(["_p", "votes", "created_at"], ascending=[True, False, False])

    st.caption(f"{len(view):,}건" + (" · 완료·보류를 보려면 상태에서 고르세요" if set(status_sel) == set(OPEN_STATUSES) else ""))
    for row in view.itertuples():
        _render_card(row, is_admin)

    if is_admin:
        st.download_button("엑셀 다운로드", ideas_xlsx(df), file_name="개발_아이디어.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           icon=":material/download:", key="idea_dl")

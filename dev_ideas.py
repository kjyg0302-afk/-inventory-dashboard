"""개발 아이디어·개선 요청 게시판 (dev_ideas).

누구나 아이디어·불편·버그를 남기고, 관리자가 상태(접수→검토중→진행중→완료/보류)와 답변을 단다.
계정이 캠프 단위로 공유되므로 '공감'은 사람별로 막지 않고 숫자만 올린다(한 화면 세션에서 1번)."""

import pandas as pd
from sqlalchemy import text

from db import get_db_connection

CATEGORIES = ["기능 아이디어", "개선 요청", "버그·오류", "데이터 문의"]
PRIORITIES = ["높음", "보통", "낮음"]
STATUSES = ["접수", "검토중", "진행중", "완료", "보류"]
OPEN_STATUSES = ["접수", "검토중", "진행중"]


def list_ideas():
    conn = get_db_connection()
    return conn.query("select * from dev_ideas order by created_at desc", ttl=0)


def create_idea(title, body, category, priority, related, author):
    conn = get_db_connection()
    with conn.session as s:
        new_id = s.execute(
            text(
                """
                insert into dev_ideas (title, body, category, priority, related, author)
                values (:t, :b, :c, :p, :r, :a) returning id
                """
            ),
            {"t": title.strip(), "b": (body or "").strip() or None, "c": category, "p": priority,
             "r": related or None, "a": (author or "").strip() or None},
        ).scalar()
        s.commit()
    return new_id


def update_idea(idea_id, **fields):
    """관리자: 상태·우선순위·답변 등을 고친다. 완료로 바뀌면 완료 시각을 남긴다."""
    allowed = {"status", "priority", "category", "admin_note", "title", "body", "related"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    sets += ", updated_at = now()"
    if "status" in fields:
        sets += ", done_at = case when :status = '완료' then coalesce(done_at, now()) else null end"
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text(f"update dev_ideas set {sets} where id = :id"), {**fields, "id": int(idea_id)})
        s.commit()


def vote_idea(idea_id):
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text("update dev_ideas set votes = votes + 1 where id = :id"), {"id": int(idea_id)})
        s.commit()


def delete_idea(idea_id):
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text("delete from dev_ideas where id = :id"), {"id": int(idea_id)})
        s.commit()


def ideas_xlsx(df):
    import io

    out = io.BytesIO()
    cols = {"id": "번호", "title": "제목", "category": "구분", "priority": "우선순위", "status": "상태",
            "related": "관련 화면", "votes": "공감", "author": "작성자", "body": "내용", "admin_note": "답변",
            "created_at": "등록", "done_at": "완료"}
    x = df[list(cols)].rename(columns=cols)
    for c in ("등록", "완료"):
        x[c] = pd.to_datetime(x[c], utc=True).dt.tz_convert("Asia/Seoul").dt.strftime("%Y-%m-%d %H:%M")
    x.to_excel(out, index=False, sheet_name="개발 아이디어")
    return out.getvalue()

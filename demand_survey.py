"""캠프별 이슈 부품 수요조사 (demand_surveys / demand_survey_responses).

관리자가 대상 부품·대상 캠프·마감일을 정해 조사를 요청하면, 각 캠프가 부품마다
① 부품 때문에 정비대기 중인 수량 ② 조사 기간(관리자가 1주·2주 등으로 정함) 예상 사용량을 적는다.
캠프는 조사가 열려 있는 동안 몇 번이든 고쳐 저장할 수 있고(캠프×부품당 1줄, upsert),
관리자가 마감하면 더 이상 고칠 수 없다.
"""

import json

import pandas as pd
from sqlalchemy import text

from db import get_db_connection


def list_surveys():
    conn = get_db_connection()
    return conn.query("select * from demand_surveys order by created_at desc", ttl=0)


def list_open_surveys_for_camp(camp):
    conn = get_db_connection()
    return conn.query(
        "select * from demand_surveys where status = 'open' and camps ? :camp order by created_at desc",
        params={"camp": camp},
        ttl=0,
    )


def get_responses(survey_id, camp=None):
    conn = get_db_connection()
    sql = "select * from demand_survey_responses where survey_id = :sid"
    params = {"sid": int(survey_id)}
    if camp:
        sql += " and camp = :camp"
        params["camp"] = camp
    return conn.query(sql, params=params, ttl=0)


def create_survey(title, note, due_date, items, camps, created_by, weeks=1):
    """items: [{"c": SKU, "n": 품목명}], camps: [캠프명]"""
    conn = get_db_connection()
    with conn.session as s:
        new_id = s.execute(
            text(
                """
                insert into demand_surveys (title, note, due_date, items, camps, created_by, weeks)
                values (:t, :n, :d, cast(:items as jsonb), cast(:camps as jsonb), :by, :w) returning id
                """
            ),
            {"t": title.strip(), "n": (note or "").strip() or None, "d": due_date,
             "items": json.dumps(items, ensure_ascii=False), "camps": json.dumps(camps, ensure_ascii=False),
             "by": created_by, "w": int(weeks)},
        ).scalar()
        s.commit()
    return new_id


def set_survey_status(survey_id, status):
    conn = get_db_connection()
    with conn.session as s:
        s.execute(
            text(
                "update demand_surveys set status = :st, "
                "closed_at = case when :st = 'closed' then now() else null end where id = :id"
            ),
            {"st": status, "id": int(survey_id)},
        )
        s.commit()


def set_survey_weeks(survey_id, weeks):
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text("update demand_surveys set weeks = :w where id = :id"), {"w": int(weeks), "id": int(survey_id)})
        s.commit()


def set_survey_camps(survey_id, camps):
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text("update demand_surveys set camps = cast(:c as jsonb) where id = :id"),
                  {"c": json.dumps(list(camps), ensure_ascii=False), "id": int(survey_id)})
        s.commit()


def delete_survey(survey_id):
    conn = get_db_connection()
    with conn.session as s:
        s.execute(text("delete from demand_survey_responses where survey_id = :id"), {"id": int(survey_id)})
        s.execute(text("delete from demand_surveys where id = :id"), {"id": int(survey_id)})
        s.commit()


def save_responses(survey_id, camp, rows, submitted_by):
    """rows: [{"item_code", "wait_qty", "use_qty", "memo"}] — 캠프×부품 단위로 덮어쓴다.
    마감된 조사에는 저장하지 않는다(화면을 열어둔 사이 마감된 경우). 저장했으면 True."""
    conn = get_db_connection()
    with conn.session as s:
        status = s.execute(text("select status from demand_surveys where id = :id"), {"id": int(survey_id)}).scalar()
        if status != "open":
            return False
        for r in rows:
            s.execute(
                text(
                    """
                    insert into demand_survey_responses
                        (survey_id, camp, item_code, wait_qty, use_qty, memo, submitted_by, updated_at)
                    values (:sid, :camp, :code, :w, :u1, :memo, :by, now())
                    on conflict (survey_id, camp, item_code) do update set
                        wait_qty = excluded.wait_qty, use_qty = excluded.use_qty,
                        memo = excluded.memo, submitted_by = excluded.submitted_by, updated_at = now()
                    """
                ),
                {"sid": int(survey_id), "camp": camp, "code": r["item_code"], "w": int(r["wait_qty"]),
                 "u1": int(r["use_qty"]), "memo": (r.get("memo") or "").strip() or None,
                 "by": submitted_by},
            )
        s.commit()
    return True


def as_list(v):
    """jsonb 컬럼이 드라이버에 따라 list 또는 str로 올 수 있어 통일한다."""
    if isinstance(v, str):
        return json.loads(v)
    return list(v) if v is not None else []


def survey_weeks(survey_row):
    w = survey_row.get("weeks")
    return int(w) if w is not None and w == w else 1


def survey_items(survey_row):
    return pd.DataFrame(as_list(survey_row["items"]), columns=["c", "n"])

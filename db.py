"""Supabase(Postgres) 연결 헬퍼."""

import streamlit as st
from streamlit.connections import SQLConnection

DB_CONN_NAME = "supabase_db"


class ClosingSQLConnection(SQLConnection):
    """st.connection(type="sql")과 같지만 query()가 쓴 DB 연결을 바로 돌려준다.

    Streamlit 1.60의 SQLConnection.query는 engine.connect()로 연결을 열고 닫지 않아서, 파이썬
    가비지 컬렉터가 돌 때까지 연결이 풀에 반납되지 않는다. 한 화면에서 쿼리를 여러 번 하면 풀(5+10개)이
    다 차서 30초씩 멈추고 TimeoutError가 난다 (2026-12-15 창고 현황 탭 테스트에서 확인).
    캐시(ttl)·재시도 동작은 원래 query와 같게 유지한다."""

    def query(self, sql, *, show_spinner="Running `sql.query(...)`.", ttl=None, index_col=None,
              chunksize=None, params=None, **kwargs):
        import pandas as pd
        from sqlalchemy import text
        from sqlalchemy.exc import DatabaseError, InternalError, OperationalError
        from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

        @retry(
            after=lambda _: self.reset(),
            stop=stop_after_attempt(3),
            reraise=True,
            retry=retry_if_exception_type((DatabaseError, InternalError, OperationalError)),
            wait=wait_fixed(1),
        )
        def _query(instance_id, sql, index_col=None, chunksize=None, params=None, **kwargs):  # noqa: ARG001
            with self._instance.connect() as conn:
                return pd.read_sql(text(sql), conn, index_col=index_col, chunksize=chunksize,
                                   params=params, **kwargs)

        # 원래 구현처럼 연결·ttl별로 캐시가 따로 잡히게 이름을 바꾼다.
        _query.__qualname__ = f"{_query.__qualname__}_{self._connection_name}_{str(ttl).replace('.', '_')}"
        _query = st.cache_data(show_spinner=show_spinner, ttl=ttl)(_query)
        return _query(self._connection_instance_id, sql, index_col=index_col, chunksize=chunksize,
                      params=params, **kwargs)


def get_db_connection():
    try:
        return st.connection(DB_CONN_NAME, type=ClosingSQLConnection)
    except Exception as e:
        st.error(
            "DB 연결 정보를 찾을 수 없습니다. .streamlit/secrets.toml.example을 참고해 "
            "secrets.toml을 만들거나 Streamlit Cloud의 Secrets 설정에 등록해주세요.\n\n"
            f"({e})",
            icon=":material/error:",
        )
        st.stop()

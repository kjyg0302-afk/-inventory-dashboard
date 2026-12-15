-- 캠프 재고 현황판이 사용하는 저장소 스키마.
-- Supabase 프로젝트의 SQL Editor에서 한 번만 실행하면 됩니다.

create table if not exists app_data (
    key text primary key,
    data jsonb not null,
    updated_at timestamptz not null default now()
);

-- 재고/사용량 엑셀 업로드·태블로 동기화처럼 app_data를 통째로 덮어쓰기 직전의 스냅샷.
-- 잘못된 파일을 올려도 직전 상태로 되돌릴 수 있도록 key별 최근 30개만 유지한다.
create table if not exists data_backups (
    id bigserial primary key,
    key text not null,
    data jsonb not null,
    reason text,
    backed_up_at timestamptz not null default now()
);

create index if not exists idx_data_backups_key on data_backups (key, backed_up_at desc);

-- 캠프별(물류창고 포함) 구글챗 웹훅 URL. 재고이관 요청/승인/거절/입고완료 시점마다
-- 그 시점에 처리해야 할 캠프 담당자에게 알림을 보내는 데 쓴다.
create table if not exists camp_chat_webhooks (
    camp text primary key,
    webhook_url text not null,
    updated_at timestamptz not null default now()
);

-- 캠프별 로그인 비밀번호(PIN). 개인별 계정이 아니라 캠프 하나당 비밀번호 하나를 공유하는
-- 가벼운 방식이라, 비밀번호는 그대로 저장하지 않고 salt+해시("salt$sha256digest")로 저장한다.
create table if not exists camp_credentials (
    camp text primary key,
    password_hash text not null,
    updated_at timestamptz not null default now()
);

-- 캠프 간 재고 이관 요청/승인/입고 처리 이력
create table if not exists transfer_requests (
    id bigserial primary key,
    item_code text not null,
    item_name text not null,
    from_camp text not null,
    to_camp text not null,
    qty integer not null,
    amt numeric,
    status text not null default 'requested',  -- requested / in_transit / completed / rejected
    requested_by text not null,
    requested_at timestamptz not null default now(),
    approved_by text,
    approved_at timestamptz,
    received_by text,
    received_at timestamptz,
    reject_reason text
);

-- 기존 DB에는 컬럼만 추가 (create table if not exists는 이미 있는 테이블엔 적용 안 됨)
alter table transfer_requests add column if not exists reject_reason text;
-- 수량 조정: qty는 "보낼(승인된) 수량", requested_qty는 처음 요청 수량, received_qty는
-- 받는 캠프가 검수 후 실제로 입고한 수량. 보내는 캠프가 가능한 만큼만 승인하거나,
-- 받는 캠프가 실제 받은 수량으로 입고처리할 수 있어서 세 값이 다를 수 있다.
alter table transfer_requests add column if not exists requested_qty integer;
alter table transfer_requests add column if not exists received_qty integer;
update transfer_requests set requested_qty = qty where requested_qty is null;

create index if not exists idx_transfer_requests_item on transfer_requests (item_code);
create index if not exists idx_transfer_requests_status on transfer_requests (status);

-- 박스히어로 출고 건별 품목 라인 캐시. 출고 목록 API에는 품목 정보가 없어 건마다 상세를 따로
-- 조회해야 하는데(건당 1~2초), 출고 기록은 거의 바뀌지 않으므로 한 번 받은 상세를 저장해두고
-- revision이 같으면 재사용한다. lines: [{"item_id", "sku", "name", "qty"}] (금액은 표시할 때
-- 현재 판매가로 계산). memo에는 보통 받는 캠프명이 적혀 있다.
create table if not exists boxhero_out_tx (
    tx_id bigint primary key,
    revision integer,
    transaction_time timestamptz not null,
    memo text,
    partner text,
    lines jsonb not null,
    fetched_at timestamptz not null default now()
);

create index if not exists idx_boxhero_out_tx_time on boxhero_out_tx (transaction_time);

-- 박스히어로 입고 건 (2026-12-15). 출고(boxhero_out_tx)와 같은 구조 — 창고 현황의 입출고 내역 필터용.
create table if not exists boxhero_in_tx (
    tx_id bigint primary key,
    revision integer,
    transaction_time timestamptz not null,
    memo text,
    partner text,
    lines jsonb not null,
    fetched_at timestamptz not null default now()
);

create index if not exists idx_boxhero_in_tx_time on boxhero_in_tx (transaction_time);

-- 박스히어로 물류창고 재고 스냅샷 (일별 1건). 박스히어로 API는 현재 시점 재고만 주기 때문에,
-- 창고 현황 탭을 열 때마다 그날의 스냅샷을 기록해 월별 추이를 쌓아나간다.
create table if not exists warehouse_snapshots (
    snapshot_date date primary key,
    total_qty numeric not null,
    total_amt numeric not null,
    item_count integer not null,
    created_at timestamptz not null default now()
);

-- 캠프 -> 물류창고 발주 요청/승인/입고 처리 이력.
-- 승인은 "창고에서 발송 준비" 단계일 뿐, 박스히어로 실제 재고는 건드리지 않는다
-- (박스히어로 반영은 수동으로 처리). 입고완료 시에만 캠프 쪽 재고 데이터에 반영한다.
create table if not exists warehouse_orders (
    id bigserial primary key,
    item_code text not null,
    item_name text not null,
    to_camp text not null,
    qty integer not null,
    amt numeric,
    weekly_avg_usage numeric,
    reason text,
    status text not null default 'requested',  -- requested / in_transit / completed / rejected
    requested_by text not null,
    requested_at timestamptz not null default now(),
    approved_by text,
    approved_at timestamptz,
    received_by text,
    received_at timestamptz
);

create index if not exists idx_warehouse_orders_item on warehouse_orders (item_code);
create index if not exists idx_warehouse_orders_status on warehouse_orders (status);

-- 사용량 로우 데이터(관계형, 부품x캠프x연도x월x주 단위 합계).
-- (year, week) 단위로 누적된다: 업로드된 파일에 들어있는 주만 지우고 다시 채우므로,
-- 1주치만 올리든 과거 데이터까지 포함해 통째로 다시 올리든 포함된 주만 최신화되고
-- 나머지 주는 그대로 남는다.
-- usage 요약 JSON(app_data)이 미리 정해둔 모양(월별/주별 등)으로만 볼 수 있는 것과 달리,
-- 이 테이블은 SQL로 어떤 기준으로든 자유롭게 집계할 수 있고, 예측(forecast) 등에도 바로 쓸 수 있다.
create table if not exists usage_facts (
    id bigserial primary key,
    year integer not null,
    month integer not null,
    week integer not null,
    camp text not null,
    item_code text not null,
    item_name text,
    qty numeric not null default 0,
    amt numeric not null default 0
);

create index if not exists idx_usage_facts_item on usage_facts (item_code);
create index if not exists idx_usage_facts_camp on usage_facts (camp);
create index if not exists idx_usage_facts_year_month on usage_facts (year, month);
create index if not exists idx_usage_facts_year_week on usage_facts (year, week);

-- 캠프별 x 품목별 x 월별 수요 예측 (캠프 담당자가 직접 입력).
-- historical_avg_qty는 입력 시점의 최근 3개월 평균(참고용 스냅샷)이라 나중에 재계산해도 안 바뀐다.
-- 추후 회귀분석 기반 자동 예측으로 대체/보완할 수 있도록 값만 갱신하면 되는 구조로 둔다.
create table if not exists demand_forecasts (
    id bigserial primary key,
    camp text not null,
    item_code text not null,
    item_name text,
    forecast_year integer not null,
    forecast_month integer not null,
    predicted_qty numeric not null,
    historical_avg_qty numeric,
    entered_by text not null,
    entered_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (camp, item_code, forecast_year, forecast_month)
);

create index if not exists idx_demand_forecasts_camp_month
    on demand_forecasts (camp, forecast_year, forecast_month);
create index if not exists idx_demand_forecasts_item on demand_forecasts (item_code);

-- 재고 금액 주단위 누적 현황 (SKU 단위). 창고 요약 스냅샷(warehouse_snapshots)과 달리 SKU별
-- 수량과 그 시점 단가를 따로 남겨서, 나중에 판매가가 바뀌어도 qty에 원하는 기준의 단가를
-- 다시 곱해 동일한 기준으로 재고 금액을 재계산할 수 있게 한다.
-- ISO 연도/주차(year, week) 단위로 한 묶음씩 누적된다 (예: 2026-W38 재고현황 800행,
-- 2026-W39 재고현황 805행, ...). 같은 주 안에서 여러 번 갱신되면 그 주의 행을 덮어쓸 뿐,
-- 주가 바뀌면 새 행 묶음이 추가되고 지난 주들은 그대로 남는다.
-- source: 'camp' (캠프별, camp 컬럼에 캠프명) / 'warehouse' (물류창고, camp = '').
create table if not exists inventory_value_snapshots (
    id bigserial primary key,
    year integer not null,
    week integer not null,          -- ISO 주차 (1~53)
    period_label text not null,     -- 표시용, 예: '2026-W38'
    snapshot_date date not null,    -- 그 주 안에서 마지막으로 갱신된 날짜 (참고용)
    source text not null,
    camp text not null default '',
    item_code text not null,
    item_name text,
    qty numeric not null default 0,
    unit_price numeric,
    amt numeric not null default 0,
    created_at timestamptz not null default now(),
    unique (year, week, source, camp, item_code)
);

create index if not exists idx_inv_value_snap_period on inventory_value_snapshots (year, week);
create index if not exists idx_inv_value_snap_item on inventory_value_snapshots (item_code);
create index if not exists idx_inv_value_snap_source on inventory_value_snapshots (source, year, week);

-- SKU를 임의의 카테고리로 묶어서 관리 (예: "킥보드 단종 예정"). 카테고리 하나에 SKU 여러 개가
-- 속하고, 이 매핑을 기준으로 재고 금액/월 사용 금액을 따로 모아 볼 수 있다.
create table if not exists sku_categories (
    id bigserial primary key,
    category text not null,
    item_code text not null,
    created_at timestamptz not null default now(),
    unique (category, item_code)
);

create index if not exists idx_sku_categories_category on sku_categories (category);
create index if not exists idx_sku_categories_item on sku_categories (item_code);

-- 사용량 로우 데이터(원본 정비내역 엑셀의 건별 행, 집계하지 않고 그대로 보관).
-- usage_facts가 부품x캠프x연도x월x주 단위 "합계"만 가진 것과 달리, 여기는 기기(차량)별/
-- 티켓별로 쪼개진 원본 그대로를 남겨서, 기기당 사용금액처럼 더 세밀한 집계가 필요할 때
-- 다시 원본에서 계산할 수 있게 한다.
-- usage_facts와 동일하게 (year, week) 단위로 누적된다.
create table if not exists usage_transactions (
    id bigserial primary key,
    year integer not null,
    month integer not null,
    week integer not null,
    camp text not null,
    item_code text not null,
    device_no text,
    ticket_id text,
    barcode text,
    qty numeric not null default 0,
    unit_price numeric,
    amt numeric not null default 0,
    status text,
    service_date date,
    worker text,
    created_at timestamptz not null default now()
);

create index if not exists idx_usage_transactions_item on usage_transactions (item_code);
create index if not exists idx_usage_transactions_camp on usage_transactions (camp);
create index if not exists idx_usage_transactions_device on usage_transactions (device_no);
create index if not exists idx_usage_transactions_year_week on usage_transactions (year, week);

-- 사용량 원본 엑셀 반영 기록. 어떤 파일을 언제 반영했고 어느 정비완료 날짜를 교체했는지 남겨서,
-- 사용량데이터 폴더에 새로 추가된 파일만 골라 반영하는 데 쓴다. skipped: 기존보다 건수가 크게
-- 적어서 교체하지 않은 날짜 [{"date", "new", "existing"}].
create table if not exists usage_ingest_log (
    id bigserial primary key,
    file_name text not null,
    file_size bigint,
    date_min date,
    date_max date,
    rows_saved integer,
    dates_replaced integer,
    skipped jsonb,
    ingested_by text,
    ingested_at timestamptz not null default now()
);

-- 거래처(공급업체) 마스터. 내자(국내)/외자(해외) 구분만 두고, 담당자 연락처는 참고용 메모.
create table if not exists vendors (
    id bigserial primary key,
    name text not null unique,
    vendor_type text not null,  -- '내자' / '외자'
    contact text,
    note text,
    created_at timestamptz not null default now()
);


-- (예전 vendor_orders / vendor_order_items는 2026-10 purchase_lines / purchase_receipts로 대체되어 삭제)

-- 발주서 엑셀 양식 원본. 가장 최근 업로드가 현재 양식.
-- 나인봇 단가가 들어있어서 공개 GitHub 저장소 대신 DB에 보관한다 (readonly_viewer 권한 미부여).
create table if not exists po_templates (
    id bigserial primary key,
    file_name text not null,
    file_bytes bytea not null,
    uploaded_by text,
    uploaded_at timestamptz not null default now()
);

-- 양식의 "부품 정보 RAWDATA" 시트에서 뽑은 부품 카탈로그. 양식을 올릴 때마다 통째로 교체.
create table if not exists parts_catalog (
    package_no text primary key,   -- 거래처(나인봇) 부품번호 AB.xx
    sku text,                      -- 우리 SKU (앱 품목코드와 같은 체계)
    name_ko text,
    desc_en text,
    mpq numeric,                   -- 포장 단위
    price_low numeric,             -- 단가 (1-499)
    price_high numeric,            -- 단가 (500-5000), 양식 수식이 쓰는 기본 단가
    category text,
    updated_at timestamptz not null default now()
);

create index if not exists idx_parts_catalog_sku on parts_catalog (sku);


-- ===== 구매 E2E (구매요청 → PO → 선적 → 입고 → 대금) =====
-- 구매팀 E2E 엑셀(발주관리 시트) 한 줄 = PO 라인 1행. 2026-10 엑셀을 가져와 앱이 원본이 됐고,
-- 전환 기간엔 엑셀을 다시 올리면 바뀐 줄만 갱신한다 (purchase_import.py).
-- 입고수량·미입고·상태·리드타임은 purchase_receipts에서 조회할 때 계산한다 (저장 안 함).
create table if not exists purchase_lines (
    id bigserial primary key,
    line_no text not null unique,      -- 관리번호 (L0001…). 엑셀에 없거나 중복이면 새로 부여
    fingerprint text,                  -- PO번호|제조사PN|품명|발주수량#순번 — 관리번호 없는 줄 재매칭용
    pr_no text,                        -- 구매요청(PR) 번호
    pr_requested_on date,
    pr_approved_on date,
    pr_dept text,
    pr_requester text,
    pr_basis text,                     -- 구매요청 근거
    category text,                     -- 품목 유형
    po_no text,                        -- 2026PO_034 형식 (발주서에는 GBIKE- 접두어를 붙여 출력)
    po_approved_on date,
    buyer text,                        -- 구매 담당자
    supply_type text,                  -- '내자' / '외자'
    pi_no text,
    supplier text,
    item_code text,                    -- 우리 SKU (비어 있으면 조회 시 parts_catalog로 보완)
    item_name text,
    mfr_pn text,                       -- 제조사 PN (나인봇 AB.xx = parts_catalog.package_no)
    spec text,
    qty numeric not null,
    unit_price numeric,
    currency text,
    amount numeric,
    fx_rate numeric,
    amount_krw numeric,
    contract_due date,                 -- 계약 납기
    bl_no text,
    import_decl_no text,               -- 수입신고필증 번호
    excel_status text,                 -- 엑셀 납품 진행 상태 (생산 중 등) — 입고 전 표시용
    destination text,                  -- 입고처 (대구=국내 창고, 태국/LA/MEMPHIS… 해외 거점)
    tax_invoice_on date,
    paid_on date,
    pay_status text,
    note text,
    source text not null default 'excel',  -- 'excel' / 'app'
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists idx_purchase_lines_po on purchase_lines (po_no);
create index if not exists idx_purchase_lines_item on purchase_lines (item_code);
create index if not exists idx_purchase_lines_pn on purchase_lines (mfr_pn);

-- 입고 기록. 분할 입고면 여러 행. source='excel'은 엑셀의 누적 입고값(줄당 1행),
-- 'app'은 앱에서 등록한 입고 — 앱 입고가 있는 줄은 엑셀 재업로드 때 입고값을 덮지 않는다.
create table if not exists purchase_receipts (
    id bigserial primary key,
    line_id bigint not null references purchase_lines(id) on delete cascade,
    qty numeric not null,
    received_on date,
    location text,
    source text not null,
    entered_by text,
    created_at timestamptz not null default now()
);
create index if not exists idx_purchase_receipts_line on purchase_receipts (line_id);

-- 입고 예정 (2026-12-11). PI(선적) × 품목 × 수량 × 예정일. PO 한 줄이 여러 PI로 나뉘어 올 수 있어
-- PO 줄(purchase_lines)과 따로 둔다. '입고 확인'하면 purchase_receipts(source='app')에 입고를 남기고
-- receipt_id로 묶는다 (확인 취소 때 그 입고 기록을 지운다). 미입고 현황의 예상 입고일은 이 표를 먼저 본다.
create table if not exists inbound_schedule (
    id bigserial primary key,
    pi_no text not null,
    po_no text,
    line_id bigint references purchase_lines(id) on delete set null,
    mfr_pn text,                                  -- PI에 적힌 제조사 PN
    item_name text,
    qty numeric not null,                         -- 이번 PI 수량
    eta_on date,                                  -- 입고 예정일
    pay_status text,                              -- 지급 완료 / 지급 예정
    status text not null default 'scheduled',     -- scheduled / received
    received_qty numeric,
    received_on date,
    received_by text,
    receipt_id bigint,
    note text,
    created_by text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists idx_inbound_schedule_line on inbound_schedule (line_id);
create index if not exists idx_inbound_schedule_pi on inbound_schedule (pi_no);

-- 입고검사 (2026-11). 킥보드·자전거 본체를 QR(시리얼 번호)로 한 대씩 검사한다 (inspection.py).
-- 검사 건 = 입고 리스트 한 묶음. 구매 줄(line_id)과 연결하면 OK 한 대마다 purchase_receipts에 입고 1개를 남긴다.
create table if not exists inspection_batches (
    id bigserial primary key,
    name text not null,
    device_type text not null,          -- 킥보드 / 자전거 (검사 항목은 app_data 'inspection_checklists')
    model text,
    po_no text,
    line_id bigint references purchase_lines(id) on delete set null,
    expected_qty integer,
    status text not null default '진행',  -- 진행 / 완료
    created_by text,
    created_at timestamptz not null default now()
);

-- 입고 리스트의 시리얼 목록. 비어 있으면 아무 번호나 검사할 수 있다.
create table if not exists inspection_expected_serials (
    batch_id bigint not null references inspection_batches(id) on delete cascade,
    serial text not null,
    primary key (batch_id, serial)
);

-- 검사 기록. 같은 시리얼을 다시 검사(NG 후 재검사)하면 행이 하나 더 생기고 최신 행이 그 기기의 결과다.
-- 나중에 기기 대장(기기 번호 관리)의 시작점이 된다.
create table if not exists device_inspections (
    id bigserial primary key,
    batch_id bigint not null references inspection_batches(id) on delete cascade,
    serial text not null,
    result text not null,               -- OK / NG
    items jsonb not null,               -- [{"item": "외관 검사", "result": "OK"}, ...]
    note text,
    inspector text not null,            -- 검사자 이름 (로그인 계정은 캠프 단위라 따로 받는다)
    account text,                       -- 로그인 계정
    receipt_id bigint references purchase_receipts(id) on delete set null,
    inspected_at timestamptz not null default now()
);
create index if not exists idx_device_inspections_batch on device_inspections (batch_id);
create index if not exists idx_device_inspections_serial on device_inspections (serial);

-- 검사 사진. Storage 키 없이 DB에 넣으려고 긴 변 1280px JPEG로 줄여서 저장한다.
create table if not exists inspection_photos (
    id bigserial primary key,
    inspection_id bigint not null references device_inspections(id) on delete cascade,
    item text,                          -- 어느 검사 항목에서 찍은 사진인지
    image bytea not null,
    created_at timestamptz not null default now()
);
create index if not exists idx_inspection_photos_inspection on inspection_photos (inspection_id);

-- 개발 아이디어·개선 요청 게시판 (2026-12-02). 누구나 등록, 상태·답변은 관리자.
create table if not exists dev_ideas (
    id bigserial primary key,
    title text not null,
    body text,
    category text not null default '기능 아이디어',   -- 기능 아이디어 / 개선 요청 / 버그·오류 / 데이터 문의
    priority text not null default '보통',           -- 높음 / 보통 / 낮음
    status text not null default '접수',             -- 접수 / 검토중 / 진행중 / 완료 / 보류
    related text,                                    -- 관련 화면(메뉴 이름)
    author text,
    admin_note text,                                 -- 관리자 답변·진행 메모
    votes integer not null default 0,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    done_at timestamptz
);
create index if not exists idx_dev_ideas_status on dev_ideas (status, created_at desc);

-- 캠프별 이슈 부품 수요조사 (2026-12-10). 관리자가 부품·캠프·마감일을 정해 요청하고,
-- 캠프가 부품마다 정비대기 / 조사 기간(1주·2주 등) 예상 사용량을 적는다.
create table if not exists demand_surveys (
    id bigserial primary key,
    title text not null,
    note text,
    due_date date,
    items jsonb not null,                          -- [{"c": SKU, "n": 품목명}]
    camps jsonb not null,                          -- 대상 캠프 이름 목록
    weeks smallint not null default 1,             -- 예상 사용량 조사 기간(주)
    status text not null default 'open',           -- open / closed
    created_by text,
    created_at timestamptz not null default now(),
    closed_at timestamptz
);
create table if not exists demand_survey_responses (
    survey_id bigint not null references demand_surveys(id) on delete cascade,
    camp text not null,
    item_code text not null,
    wait_qty integer not null default 0,           -- 이 부품 때문에 정비대기 중인 수량
    use_qty integer not null default 0,            -- 조사 기간(weeks) 동안 예상 사용량
    memo text,
    submitted_by text,
    updated_at timestamptz not null default now(),
    primary key (survey_id, camp, item_code)
);

-- 보안 (2026-11-04): public 스키마의 모든 표에 RLS를 켠다. Supabase 공개 키(anon/authenticated)로
-- 들어오는 REST 접근은 정책이 없어 전부 막히고, 앱은 postgres(RLS 우회)로 접속해 영향 없다.
-- readonly_viewer는 SELECT 권한이 있는 표만 읽기 정책으로 그대로 읽는다.
-- 새 표를 만든 뒤 이 블록을 다시 실행할 것 (여러 번 실행해도 안전).
do $$
declare t record;
begin
  for t in select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
           where n.nspname = 'public' and c.relkind = 'r' loop
    execute format('alter table public.%I enable row level security', t.relname);
    if has_table_privilege('readonly_viewer', format('public.%I', t.relname), 'select')
       and not exists (select 1 from pg_policies where schemaname = 'public' and tablename = t.relname
                       and policyname = 'readonly_viewer_select') then
      execute format('create policy readonly_viewer_select on public.%I for select to readonly_viewer using (true)', t.relname);
    end if;
  end loop;
end $$;

-- 외부 읽기 전용 API (2026-11-12): 동료가 만든 HTML 화면이 Supabase REST(공개 키 + 로그인)로 읽는다.
-- api_readers에 등록된 Supabase Auth 계정만 행이 보이고, 그 외(anon, 다른 가입자)는 0행.
-- 수량만 공개하고 금액·단가는 뺀다. 계정 접근을 끊으려면 api_readers에서 그 줄을 지우면 된다.
create table if not exists api_readers (
    user_id uuid primary key,
    email text,
    note text,
    created_at timestamptz not null default now()
);
alter table api_readers enable row level security;

create or replace view api_camp_stock as
select it->>'c' as sku, it->>'n' as item_name, x.key as camp, (x.value->>0)::numeric as qty,
       d.updated_at as data_updated_at
from app_data d
cross join lateral jsonb_array_elements(d.data->'items') it
cross join lateral jsonb_each(it->'x') x
where d.key = 'inventory'
  and exists (select 1 from api_readers r where r.user_id = auth.uid());

create or replace view api_usage_weekly as
select year, month, week, camp, item_code as sku, item_name, qty
from usage_facts
where exists (select 1 from api_readers r where r.user_id = auth.uid());

revoke all on api_camp_stock, api_usage_weekly from public, anon, authenticated;
grant select on api_camp_stock, api_usage_weekly to authenticated;

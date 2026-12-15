@echo off
chcp 65001 > nul
rem 작업 스케줄러 자동 실행용: 멈추지 않고 결과를 logs\bigquery_sync.log 에 남긴다.
rem 1) 박스히어로 입고·출고 새 건 저장  2) 빅쿼리 캠프 재고 반영 (실패하면 PC 알림창 - 주로 로그인 만료)
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
if not exist logs mkdir logs
echo ===== %date% %time% ===== >> logs\bigquery_sync.log
python scripts\sync_boxhero_tx.py >> logs\bigquery_sync.log 2>&1
echo boxhero_exit=%errorlevel% >> logs\bigquery_sync.log
python scripts\sync_bigquery_inventory.py --apply >> logs\bigquery_sync.log 2>&1
set RC=%errorlevel%
echo exit=%RC% >> logs\bigquery_sync.log
if not "%RC%"=="0" start "" powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0notify_sync_failed.ps1"

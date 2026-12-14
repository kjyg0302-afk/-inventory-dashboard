@echo off
chcp 65001 > nul
rem 작업 스케줄러 자동 실행용: 멈추지 않고 결과를 logs\bigquery_sync.log 에 남긴다.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
if not exist logs mkdir logs
echo ===== %date% %time% ===== >> logs\bigquery_sync.log
python scripts\sync_bigquery_inventory.py --apply >> logs\bigquery_sync.log 2>&1
echo exit=%errorlevel% >> logs\bigquery_sync.log

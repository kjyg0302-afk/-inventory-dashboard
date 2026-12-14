@echo off
chcp 65001 > nul
rem 빅쿼리(정비 DB) 캠프 재고로 앱 재고를 갱신한다. 더블클릭해서 실행.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
python scripts\sync_bigquery_inventory.py --apply
echo.
pause

# 빅쿼리 캠프 재고 자동 반영이 실패했을 때 PC에 알림창을 띄운다 (sync_bigquery_inventory_auto.bat 에서 호출).
Add-Type -AssemblyName PresentationFramework
$log = Join-Path (Split-Path $PSScriptRoot) "logs\bigquery_sync.log"
$tail = ""
if (Test-Path $log) { $tail = (Get-Content $log -Encoding UTF8 -Tail 4) -join "`n" }
$msg = "빅쿼리 캠프 재고 자동 반영이 실패했어요.`n`n회사 계정 로그인이 만료됐을 수 있어요. PowerShell에서 아래 명령으로 다시 로그인한 뒤, scripts 폴더의 sync_bigquery_inventory.bat 을 더블클릭해 주세요.`n`n& `"`$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd`" auth login`n`n--- 로그 끝부분 ---`n$tail"
[System.Windows.MessageBox]::Show($msg, "SCM 빅쿼리 재고 반영 실패", "OK", "Warning") | Out-Null

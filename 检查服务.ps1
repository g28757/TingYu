$ErrorActionPreference = 'Stop'
$svc=Get-CimInstance Win32_Service -Filter "Name='TingYuASR'"
if (!$svc) {throw 'The TingYuASR service is not registered.'}
$svc | Select-Object Name,State,StartMode,StartName,ProcessId,PathName | Format-List
$base = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'TingYu'
if ($svc.ProcessId) {
    Get-Process -Id $svc.ProcessId | Select-Object SessionId,StartTime,WorkingSet64 | Format-List
    & "$base\runtime\python.exe" -I -B -c "import sys; sys.path.insert(0,sys.argv[1]);import ipc;print(ipc.request('status'))" $base
}
Get-Content -LiteralPath "$base\state\engine.log" -Tail 6

# Hot update for the FireRed decoder. Keep the desktop, models and profile intact.
param([switch]$Elevated)
$ErrorActionPreference='Stop'
$root=Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'TingYu'
$source=Join-Path $PSScriptRoot 'firered.py'
$target=Join-Path $root 'firered.py'
$current=Get-CimInstance Win32_Service -Filter "Name='TingYuASR'"
$expected='"{0}\runtime\python.exe" -I -B "{0}\service.py"' -f $root
if ($current.PathName -ne $expected -or $current.StartName -notlike '*LocalService' -or $current.StartMode -ne 'Auto') {throw 'Unexpected service configuration.'}
if ((Get-Content -LiteralPath "$root\owner.sid") -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {throw 'Unexpected owner.'}
if (!$Elevated) {
    $update=Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -WindowStyle Hidden -Verb RunAs -PassThru -Wait -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"{0}"' -f $PSCommandPath),'-Elevated')
    if ($update.ExitCode -ne 0) { throw 'Decoder patch failed.' }
} else {
    Copy-Item -LiteralPath $source -Destination "$target.next" -Force
    [IO.File]::Replace("$target.next",$target,"$target.previous")
    try {
        Restart-Service -Name TingYuASR
    } catch {
        [IO.File]::Replace("$target.previous",$target,"$target.failed")
        if ((Get-Service -Name TingYuASR).Status -eq 'Stopped') {Start-Service -Name TingYuASR}
        throw
    }
}
if ((Get-FileHash -LiteralPath $source).Hash -ne (Get-FileHash -LiteralPath $target).Hash) {throw 'Unexpected installed decoder.'}
Get-Service -Name TingYuASR | Select-Object Name,Status,StartType

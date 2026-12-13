param([switch]$Portable,[switch]$ClientOnly)
$ErrorActionPreference='Stop'
$sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$base=Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'TingYu'
if ($Portable) {
    $base=Join-Path $PSScriptRoot 'work\dist'
} elseif (!$ClientOnly) {
    $script = Join-Path $PSScriptRoot 'Install-Service.ps1'
    $elevated = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -WindowStyle Hidden -Verb RunAs -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"{0}"' -f $script),'-OwnerSid',$sid) -PassThru -Wait
    if ($elevated.ExitCode -ne 0) {throw "Service setup failed. See $base\install.log"}
}
if (!(Test-Path -LiteralPath "$base\app.py")) {throw 'TingYu files missing.'}
if (!$Portable) {
    $service=Get-CimInstance Win32_Service -Filter "Name='TingYuASR'"
    if ($service.StartMode -ne 'Auto' -or $service.State -ne 'Running' -or $service.StartName -notlike '*LocalService') {throw 'The auto-start service is not running.'}
}
$shell=New-Object -ComObject WScript.Shell
$label=[string][char]0x542c + [char]0x5c7f
function New-TingYuShortcut([string]$Folder,[string]$Suffix,[string]$ArgsText) {
    $linkPath=Join-Path ([Environment]::GetFolderPath($Folder)) ($label+$Suffix+'.lnk')
    $link=$shell.CreateShortcut($linkPath)
    $link.TargetPath="$base\runtime\pythonw.exe"
    $link.Arguments=('-I -B "{0}\app.py" {1}' -f $base,$ArgsText).Trim()
    $link.WorkingDirectory=$base
    $link.IconLocation="$base\tingyu.ico,0"
    $link.Description='TingYu - Chinese and English dictation'
    $link.Save()
    Write-Output $linkPath
}
New-TingYuShortcut 'DesktopDirectory' '' ''
New-TingYuShortcut 'Programs' '' ''
if (!$Portable) { New-TingYuShortcut 'Startup' ' - UI' '--tray' }

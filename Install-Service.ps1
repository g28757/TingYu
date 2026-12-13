# Run this file once as administrator via Install.ps1.
param([Parameter(Mandatory)][ValidatePattern('^S-1-5-21-[0-9-]+$')][string]$OwnerSid)
$ErrorActionPreference = 'Stop'
$dist = Join-Path $PSScriptRoot 'work\dist'
$root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'TingYu'
$svcName = 'TingYuASR'
$binPath = '"{0}\runtime\python.exe" -I -B "{0}\service.py"' -f $root
$existing = Get-CimInstance Win32_Service -Filter "Name='TingYuASR'"
if ($existing -and $existing.PathName -ne $binPath) { throw 'Service name in use.' }
if ((Test-Path -LiteralPath $root) -and !(Test-Path -LiteralPath "$root\owner.sid")) {throw "Unexpected installation directory."}
if ((Test-Path -LiteralPath "$root\owner.sid") -and (Get-Content -LiteralPath "$root\owner.sid") -ne $OwnerSid) {throw 'Different installation owner.'}
if (!(Test-Path -LiteralPath "$dist\models\qwen\openvino_language_model.bin")) { throw 'Model not staged.' }
if ($existing) { Stop-Service -Name $svcName }
New-Item -ItemType Directory -Path $root -Force | Out-Null
Set-Content -LiteralPath "$root\owner.sid" -Value $OwnerSid -Encoding Ascii
$log = Join-Path $root 'install.log'
try {
    & "$env:SystemRoot\System32\robocopy.exe" $dist $root /E /MT:6 /COPY:DAT /R:2 /W:1 /XJ /NFL /NDL /NJH /NJS /NP /XD __pycache__ state work /XF *.pyc | Out-File -FilePath $log -Encoding utf8
    if ($LASTEXITCODE -ge 8) { throw 'Failed to copy runtime files.' }
    $cache = Join-Path $root 'state'
    New-Item -ItemType Directory -Path $cache -Force | Out-Null
    $compiled = Join-Path $PSScriptRoot 'work\sense-cache\11989409826405539486.blob'
    # A running Intel driver may retain the existing NPU cache after service shutdown.
    # Seed it on first use only. OpenVINO handles cache invalidation itself.
    $seed = Join-Path "$cache\cache" '11989409826405539486.blob'
    if ((Test-Path -LiteralPath $compiled) -and !(Test-Path -LiteralPath $seed)) {
        New-Item -ItemType Directory -Path "$cache\cache" -Force | Out-Null
        Copy-Item -LiteralPath $compiled -Destination "$cache\cache" -Force
    }
    & "$env:SystemRoot\System32\icacls.exe" $cache /grant '*S-1-5-19:(OI)(CI)(M)' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Failed to set cache directory permissions.' }
    if (!$existing) {
        New-Service -Name $svcName -DisplayName 'TingYu - Offline Speech Recognition' -StartupType Manual -BinaryPathName $binPath -Description 'Local, offline speech recognition. The service never captures microphone audio.' | Out-Null
    }
    & "$env:SystemRoot\System32\sc.exe" config $svcName start= auto obj= 'NT AUTHORITY\LocalService' | Out-File $log -Append -Encoding utf8
    if ($LASTEXITCODE -ne 0) {throw 'Could not set service identity.'}
    & "$env:SystemRoot\System32\sc.exe" failure $svcName reset= 86400 actions= restart/10000/restart/60000 | Out-File $log -Append -Encoding utf8
    Start-Service -Name $svcName
    Get-CimInstance Win32_Service -Filter "Name='TingYuASR'" | Select-Object Name,State,StartMode,StartName,ProcessId | Out-File $log -Append -Encoding utf8
} catch {
    $_ | Out-File $log -Append -Encoding utf8
    if ($existing -and $existing.State -eq 'Running' -and (Get-Service $svcName).Status -eq 'Stopped') {
        Start-Service -Name $svcName -ErrorAction SilentlyContinue
    }
    exit 1
}
exit 0

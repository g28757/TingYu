param([switch]$Elevated, [switch]$RefreshEngine)
$ErrorActionPreference = 'Stop'
$install = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'TingYu'
$files = @('frontend.py', 'phonetics.py', 'pronunciation.py', 'learning.py', 'language.py', 'personal.py',
           'dialect.py', 'dialect_ui.py', 'practice.py',
           'reading_material.py','reading.py','reading_ui.py',
           'isolation.py', 'voiceprint.py', 'voice_ui.py', 'prosody.py',
           'recordings.py', 'playback.py', 'replay_ui.py', 'review_ui.py',
           'acoustics.py','wasapi.py','accent.py','punctuation.py',
           'vocabulary.py', 'observer.py', 'learning_ui.py', 'endpoints.py', 'desktop.py', 'live_input.py', 'ui.py', 'stream.py', 'memory.py', 'app.py')
$dist = Join-Path $PSScriptRoot 'work\dist'
$assets = @('TingYuRange.exe', 'TingYuInput.exe', 'models\learning\Apache-2.0.txt', 'models\learning\gtcrn.onnx',
            'models\learning\punct.int8.onnx',
            'models\voice\n22b.onnx', 'models\voice\vox-c.onnx', 'models\voice\vox-e.onnx',
            'models\voice\camp.onnx', 'models\voice\near-license.txt', 'models\voice\near-notice.txt',
            'models\voice\NOTICE.txt', 'models\voice\tones.bin',
            'models\learning\gtcrn-license.txt', 'models\learning\macbert.int8.onnx', 'models\learning\vocab.txt',
            'models\learning\NOTICE.txt', 'models\learning\pypinyin-LICENSE.txt', 'models\learning\sounds.z')
if ($RefreshEngine) {
    $svc=Get-CimInstance Win32_Service -Filter "Name='TingYuASR'"
    if ($svc.PathName -ne ('"{0}\runtime\python.exe" -I -B "{0}\service.py"' -f $install) -or $svc.StartName -notlike '*LocalService') {
        throw 'Unexpected service identity.'
    }
    $files += @('engine.py','sense.py','firered.py','fusion.py','ipc.py','service.py')
}
if (!(Test-Path -LiteralPath "$install\runtime\pythonw.exe")) { throw 'Cannot find installed TingYu.' }
foreach ($name in $assets) {
    if (!(Test-Path -LiteralPath "$dist\$name" -PathType Leaf)) {throw "Missing staged asset: $name"}
}
if ((Get-FileHash -LiteralPath "$dist\models\learning\punct.int8.onnx").Hash -ne '65a3fb9f5ad7bfb96bf69e0dc4481df97f6ee60513c1d94ce981ba6effd524b1') {
    throw 'Unexpected bilingual punctuation model.'
}
if (!$Elevated) {
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ((Get-Content -LiteralPath "$install\owner.sid") -ne $owner) { throw 'Different TingYu owner.' }
    foreach ($name in $files) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination "$PSScriptRoot\work\dist\$name" -Force
    }
    $arguments = @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"{0}"' -f $PSCommandPath),'-Elevated')
    if ($RefreshEngine) { $arguments += '-RefreshEngine' }
    $process = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -WindowStyle Hidden -Verb RunAs -PassThru -Wait -ArgumentList $arguments
    if ($process.ExitCode -ne 0) { throw 'Desktop update failed.' }
} else {
    # Only this allowlist of desktop code, input helpers and verified new assets.
    # Existing ASR weights, the Python runtime, service configuration and profiles stay in place.
    $destination = Join-Path $install 'models\learning'
    $voiceFolder = Join-Path $install 'models\voice'
    foreach ($folder in @($install, "$install\models", $destination, $voiceFolder)) {
        if ((Test-Path -LiteralPath $folder) -and
            ((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Unexpected linked install folder.'
        }
    }
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
    New-Item -ItemType Directory -Path $voiceFolder -Force | Out-Null
    $changed = @(($assets + $files) | Where-Object {
        !(Test-Path -LiteralPath "$install\$_") -or
        (Get-FileHash -LiteralPath "$install\$_").Hash -ne (Get-FileHash -LiteralPath "$dist\$_").Hash
    })
    foreach ($name in $changed) {
        Copy-Item -LiteralPath "$dist\$name" -Destination "$install\$name.next" -Force
        if ((Get-FileHash -LiteralPath "$install\$name.next").Hash -ne (Get-FileHash -LiteralPath "$dist\$name").Hash) {
            throw "Staging failed: $name"
        }
    }
    foreach ($name in $changed) {
        if (Test-Path -LiteralPath "$install\$name") {
            [IO.File]::Replace("$install\$name.next", "$install\$name", "$install\$name.previous")
        } else {
            [IO.File]::Move("$install\$name.next", "$install\$name")
        }
    }
    if ($RefreshEngine) {
        if ($svc.State -eq 'Running') {
            Restart-Service -Name TingYuASR
        } else {
            Start-Service -Name TingYuASR
        }
    }
}
foreach ($name in ($assets + $files)) {
    if ((Get-FileHash -LiteralPath "$install\$name").Hash -ne (Get-FileHash -LiteralPath "$dist\$name").Hash) {
        throw "File verification failed: $name"
    }
}
if ($RefreshEngine -and !$Elevated) {
    $limit = (Get-Date).AddSeconds(60)
    do {
        $current = Get-CimInstance Win32_Service -Filter "Name='TingYuASR'"
        if ($current.State -eq 'Stopped') { throw 'ASR stopped during startup. Check state\engine.log.' }
        $probe = @'
import sys
sys.path.insert(0, sys.argv[1])
import ipc
try:
    status = ipc.request('status')
except Exception:
    sys.exit(1)
sys.exit(0 if status.get('loaded') and status.get('final') else 1)
'@
        & "$install\runtime\python.exe" -I -B -c $probe $install
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $limit)
    if ($LASTEXITCODE -ne 0) { throw 'ASR did not become ready.' }
}
Write-Output 'Verified installed desktop client.'

# Run with 64-bit Windows PowerShell 5.1 in STA mode, as a regular user.
# No service control, registry writes, microphone access or real installation.
param(
    [Parameter(Mandatory=$true)][string]$Setup,
    [Parameter(Mandatory=$true)][string]$Cache
)
$ErrorActionPreference='Stop'
if (([System.Security.Principal.WindowsPrincipal][System.Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Use a non-elevated terminal for this test.'
}
$root=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$exe=(Resolve-Path -LiteralPath $Setup).Path
$cachePath=(Resolve-Path -LiteralPath $Cache).Path
$qaRoot=Join-Path $root 'work\release-v1'
$qaBase=(Resolve-Path -LiteralPath $qaRoot).Path.TrimEnd('\')+'\'
if (!$cachePath.StartsWith($qaBase,[StringComparison]::OrdinalIgnoreCase)) { throw 'Use a dedicated test cache inside work\release-v1.' }
if (!$exe.StartsWith($qaBase,[StringComparison]::OrdinalIgnoreCase)) { throw 'Use a setup binary built under work\release-v1.' }
$target=[IO.Path]::Combine($qaRoot, 'test-install-'+[Guid]::NewGuid().ToString('N'))
$files=[IO.Path]::Combine($cachePath,'stage')
Add-Type -AssemblyName PresentationFramework,PresentationCore,WindowsBase,System.IO.Compression,System.IO.Compression.FileSystem
$assembly=[Reflection.Assembly]::LoadFile($exe)
$static=[Reflection.BindingFlags]'Static,NonPublic,Public'
$instance=[Reflection.BindingFlags]'Instance,NonPublic,Public'
$machine=$assembly.GetType('TingYuSetup.Machine',$true)
$desktop=$assembly.GetType('TingYuSetup.Desktop',$true)
$wizard=$assembly.GetType('TingYuSetup.Wizard',$true)
foreach ($dark in @($false,$true)) {
    foreach ($remove in @($false,$true)) {
        $window=[Activator]::CreateInstance($wizard,$instance,$null,[object[]]@($remove,$dark),$null)
        $view=$wizard.GetField('View',$instance).GetValue($window)
        $view.Content.Measure([Windows.Size]::new(578,1000))
        if (!$view.FindName('Next') -or !$view.FindName('Mark').Source -or $view.Content.DesiredSize.Height -gt 620) { throw 'Setup UI did not load.' }
        $view.Close()
    }
}
'Setup and uninstall windows loaded under both themes.'
$version=$machine.GetField('Version',$static).GetValue($null)
if (Test-Path -LiteralPath (Join-Path $cachePath 'cache.id')) {
    $desktop.GetMethod('BeginCache',$static).Invoke($null,[object[]]@($cachePath.ToString()))
    $desktop.GetMethod('Acquire',$static).Invoke($null,[object[]]@($cachePath.ToString(),$false,$null))
    'Setup worker prepared and checked the staged app.'
}
if (!(Test-Path -LiteralPath "$files\service.py")) {throw 'Provide an isolated staged payload or a prepared setup cache.'}
$copy=$machine.GetMethod('CopyVerified',$static)
$copy.Invoke($null,[object[]]@($files,$target,$null))
$check=Join-Path $target 'runtime\python.exe'
$entries=@(Get-ChildItem $target -File -Recurse)
"Copied and verified $($entries.Count) pinned files."
& $check -I -B -X utf8 (Join-Path $PSScriptRoot 'check_package.py') $target (Join-Path $root 'manifest-learning.json')
if ($LASTEXITCODE -ne 0) { throw 'Distribution test failed.' }
# Exercise the uninstaller on the isolated copy, leaving a non-owned file untouched.
$marker=$machine.GetField('Marker',$static).GetValue($null)
[IO.File]::WriteAllText((Join-Path $target $marker),"TingYu $version",[Text.Encoding]::ASCII)
$canary=Join-Path $target 'keep-me.txt'
[IO.File]::WriteAllText($canary,'unrelated')
$machine.GetMethod('RemoveFiles',$static).Invoke($null,[object[]]@($target,$false))
if ((Test-Path -LiteralPath $check) -or [IO.File]::ReadAllText($canary) -ne 'unrelated') { throw 'Unexpected uninstall result.' }
'Uninstaller removed managed files and kept an unrelated file.'
$reader=[IO.StreamReader]::new($assembly.GetManifestResourceStream('files'))
$first=$reader.ReadLine().Substring(66)
$reader.Dispose()
$bad=Join-Path $target ('input\'+$first)
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($bad))
[IO.File]::WriteAllText($bad,'bad hash')
$blocked=$false
try {
    $copy.Invoke($null,[object[]]@([IO.Path]::Combine($target,'input'),[IO.Path]::Combine($target,'out'),$null))
} catch {
    $e=$_.Exception.GetBaseException()
    $blocked=($e -is [IO.InvalidDataException]) -and $e.Message.Contains($first)
}
if (!$blocked) {throw 'A modified payload was not rejected.'}
'Blocked altered input. Package test passed.'

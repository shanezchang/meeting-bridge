param([switch]$Install, [switch]$AllowMissingCredential)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$work = Join-Path $root "build/$stamp"
$dist = Join-Path $root "dist/$stamp"

Push-Location $root
try {
    uv sync --locked --group build
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed: $LASTEXITCODE" }
    uv run --locked --group build python -I -B -X utf8 -m PyInstaller --log-level WARN --workpath $work --distpath $dist "$root/packaging/Duologue.spec"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: $LASTEXITCODE" }
} finally {
    Pop-Location
}

$exe = Join-Path $dist 'Duologue/Duologue.exe'
$previousPlatform = $env:QT_QPA_PLATFORM
$env:QT_QPA_PLATFORM = 'offscreen'
try {
    $check = Start-Process -FilePath $exe -ArgumentList '--self-check' -WorkingDirectory $work -Wait -PassThru
} finally {
    if ($null -eq $previousPlatform) { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
    else { $env:QT_QPA_PLATFORM = $previousPlatform }
}
if ($check.ExitCode -eq 5 -and $AllowMissingCredential) {
    Write-Output 'Skipping Gemini credential check (CI build).'
} elseif ($check.ExitCode -eq 5) {
    throw 'Check the Windows audio service and the Gemini credential for this user.'
} elseif ($check.ExitCode -ne 0) {
    throw "Offline package check failed: $($check.ExitCode)"
}

if ($Install) {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'Duologue.lnk'))
    $link.TargetPath = $exe
    $link.Arguments = ''
    $link.WorkingDirectory = Split-Path $exe
    $link.IconLocation = "$exe,0"
    $link.Description = 'Duologue — Mandarin-English meeting interpreter'
    $link.Save()
}
Write-Output $exe

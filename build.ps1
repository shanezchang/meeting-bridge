param([switch]$Install, [switch]$AllowMissingCredential)

$ErrorActionPreference = 'Stop'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$work = Join-Path $PSScriptRoot "build/$stamp"
$dist = Join-Path $PSScriptRoot "dist/$stamp"

uv run --no-project --isolated --python 3.13.14 --default-index https://pypi.org/simple `
    --with-requirements "$PSScriptRoot/requirements.txt" `
    --with pyinstaller==6.22.3 --with pyinstaller-hooks-contrib==2026.11 `
    python -I -B -X utf8 -m PyInstaller --log-level WARN --workpath $work --distpath $dist "$PSScriptRoot/Duologue.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: $LASTEXITCODE" }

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
    throw '请检查 Windows 音频服务和当前用户的 Gemini 凭据。'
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

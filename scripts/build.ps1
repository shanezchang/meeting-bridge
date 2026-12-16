param([switch]$Install)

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
if ($check.ExitCode -ne 0) {
    throw "Offline package check failed: $($check.ExitCode)"
}

if ($Install) {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $shell = New-Object -ComObject WScript.Shell
    $path = Join-Path $desktop 'Duologue.lnk'
    $legacy = Join-Path $desktop '译声.lnk'
    if ((Test-Path -LiteralPath $legacy) -and !(Test-Path -LiteralPath $path)) {
        $old = $shell.CreateShortcut($legacy)
        if ($old.TargetPath -like '*\Yisheng\Yisheng.exe' -and !$old.Arguments -and
            $old.Description -eq '译声 · 普通话与英语实时同传') {
            Move-Item -LiteralPath $legacy -Destination $path
        }
    }
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $exe
    $link.Arguments = ''
    $link.WorkingDirectory = Split-Path $exe
    $link.IconLocation = "$exe,0"
    $link.Description = 'Duologue — Mandarin-English meeting interpreter'
    $link.Save()
}
Write-Output $exe

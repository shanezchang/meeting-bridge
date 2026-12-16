param([switch]$Install)

$ErrorActionPreference = 'Stop'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$work = Join-Path $PSScriptRoot "build/$stamp"
$dist = Join-Path $PSScriptRoot "dist/$stamp"

uv run --no-project --isolated --python 3.13.14 --default-index https://pypi.org/simple `
    --with-requirements "$PSScriptRoot/requirements.txt" `
    --with pyinstaller==6.22.3 --with pyinstaller-hooks-contrib==2026.11 `
    python -I -B -X utf8 -m PyInstaller --log-level WARN --workpath $work --distpath $dist "$PSScriptRoot/Yisheng.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: $LASTEXITCODE" }

$exe = Join-Path $dist 'Yisheng/Yisheng.exe'
$check = Start-Process -FilePath $exe -ArgumentList '--self-check' -WorkingDirectory $work -Wait -PassThru
if ($check.ExitCode -eq 5) { throw '请检查 Windows 音频服务和当前用户的 Gemini 凭据。' }
if ($check.ExitCode -ne 0) { throw "Offline package check failed: $($check.ExitCode)" }

if ($Install) {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop '译声.lnk'))
    $link.TargetPath = $exe
    $link.Arguments = ''
    $link.WorkingDirectory = Split-Path $exe
    $link.IconLocation = "$env:SystemRoot\System32\SndVol.exe,0"
    $link.Description = '译声 · 普通话与英语实时同传'
    $link.Save()
}
Write-Output $exe

<#
.SYNOPSIS
    Đóng gói AriaDM cho Windows: tạo Python wheel/sdist và gói portable AriaDM-win64.zip trong thư mục dist/.
#>
[CmdletBinding()]
param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $ScriptDir "dist"

$PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PythonExe -or $PythonExe -like "*\WindowsApps\python*") {
    $localPy = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
    if ($localPy) { $PythonExe = $localPy.FullName }
}
if (-not $PythonExe) { throw "Không tìm thấy Python." }

if (-not $SkipTests) {
    Write-Host "🧪 Đang chạy bộ test trước khi đóng gói..." -ForegroundColor Cyan
    Push-Location $ScriptDir
    try {
        & $PythonExe -m unittest discover -s tests -v
        if ($LASTEXITCODE -ne 0) { throw "Bộ test chưa pass hoàn toàn." }
    } finally {
        Pop-Location
    }
}

New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

Write-Host "📦 Đang build Python wheel & sdist..." -ForegroundColor Cyan
$hasBuild = & $PythonExe -c "import importlib.util; print(int(importlib.util.find_spec('build') is not None))"
if ($hasBuild.Trim() -eq "1") {
    & $PythonExe -m build --no-isolation --outdir $DistDir $ScriptDir
} else {
    & $PythonExe -m pip wheel --no-deps --no-build-isolation --wheel-dir $DistDir $ScriptDir
}
if ($LASTEXITCODE -ne 0) { throw "Build wheel thất bại." }

Write-Host "🗜️  Đang tạo gói portable Windows (AriaDM-2.1.0-win64.zip)..." -ForegroundColor Cyan
$StageParent = Join-Path $env:TEMP "ariadm-pkg-stage"
$StageDir = Join-Path $StageParent "AriaDM-2.1.0"
if (Test-Path $StageParent) { Remove-Item -Recurse -Force $StageParent }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

foreach ($dirName in @("cli", "daemon", "extension")) {
    $src = Join-Path $ScriptDir $dirName
    $dst = Join-Path $StageDir $dirName
    Copy-Item -Path $src -Destination $dst -Recurse -Force
    Get-ChildItem -Path $dst -Directory -Filter "__pycache__" -Recurse -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
}

foreach ($fileName in @("pyproject.toml", "README.md", "CHANGELOG.md", "LICENSE", "install.ps1", "package_win.ps1")) {
    $srcFile = Join-Path $ScriptDir $fileName
    if (Test-Path $srcFile) {
        Copy-Item -LiteralPath $srcFile -Destination (Join-Path $StageDir $fileName) -Force
    }
}

# Thêm các script tiện ích chạy nhanh trong bản portable
$StartBat = "@echo off`r`nsetlocal`r`nset SCRIPT_DIR=%~dp0`r`nset PYTHONPATH=%SCRIPT_DIR%;%PYTHONPATH%`r`nstart `"`" /B pythonw `"%SCRIPT_DIR%daemon\server.py`"`r`n"
[System.IO.File]::WriteAllText((Join-Path $StageDir "start-daemon.bat"), $StartBat, [System.Text.Encoding]::ASCII)

$CliCmd = "@echo off`r`nsetlocal`r`nset SCRIPT_DIR=%~dp0`r`nset PYTHONPATH=%SCRIPT_DIR%;%PYTHONPATH%`r`npython `"%SCRIPT_DIR%cli\ariadm.py`" %*`r`n"
[System.IO.File]::WriteAllText((Join-Path $StageDir "ariadm.cmd"), $CliCmd, [System.Text.Encoding]::ASCII)

$ZipPath = Join-Path $DistDir "AriaDM-2.1.0-win64.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipPath -CompressionLevel Optimal
Remove-Item -Recurse -Force $StageParent

Write-Host ""
Write-Host "✅ Đóng gói hoàn tất trong $DistDir :" -ForegroundColor Green
Get-ChildItem $DistDir | Select-Object Name, Length | Format-Table -AutoSize

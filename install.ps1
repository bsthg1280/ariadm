<#
.SYNOPSIS
    Cài đặt AriaDM Native cho Windows (CLI, Daemon nền, Native Messaging Host & PATH).
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "",
    [switch]$InstallDeps,
    [switch]$Editable = $true,
    [switch]$AutoStartTask,
    [switch]$NoStartDaemon
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "🚀 Đang cài đặt AriaDM (Windows Native) từ: $ScriptDir" -ForegroundColor Cyan

function Find-PythonExe {
    $candidates = @()
    foreach ($cmd in @("python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -notlike "*\WindowsApps\python*") {
            $candidates += $found.Source
        }
    }
    $pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $resolved = & $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null
            if ($resolved -and (Test-Path $resolved)) { $candidates += $resolved.Trim() }
        } catch {}
    }
    $localPyDirs = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
    foreach ($d in $localPyDirs) {
        $exe = Join-Path $d.FullName "python.exe"
        if (Test-Path $exe) { $candidates += $exe }
    }
    $pfPyDirs = Get-ChildItem "$env:ProgramFiles\Python3*" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
    foreach ($d in $pfPyDirs) {
        $exe = Join-Path $d.FullName "python.exe"
        if (Test-Path $exe) { $candidates += $exe }
    }
    foreach ($c in $candidates | Select-Object -Unique) {
        try {
            $ok = & $c -c "import sys, importlib.util; print(int(sys.version_info >= (3, 10) and importlib.util.find_spec('pip') is not None))" 2>$null
            if ($ok.Trim() -eq "1") { return $c }
        } catch {}
    }
    foreach ($c in $candidates | Select-Object -Unique) {
        try {
            $ver = & $c -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null
            if ($ver.Trim() -eq "1") { return $c }
        } catch {}
    }
    return $null
}

function Add-ToUserPath([string]$DirPath) {
    if (-not (Test-Path $DirPath)) { return }
    $normTarget = $DirPath.TrimEnd("\").ToLowerInvariant()
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($userPath) { $parts = $userPath -split ";" | Where-Object { $_ -and $_.Trim() -ne "" } }
    $exists = $false
    foreach ($p in $parts) {
        if ($p.TrimEnd("\").ToLowerInvariant() -eq $normTarget) { $exists = $true; break }
    }
    if (-not $exists) {
        $newPath = (($parts + $DirPath) -join ";")
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        $env:Path = "$DirPath;$env:Path"
        Write-Host "  + Đã thêm vào User PATH: $DirPath" -ForegroundColor DarkGray
    }
}

if (-not $PythonExe) {
    $PythonExe = Find-PythonExe
}
if (-not $PythonExe) {
    if ($InstallDeps -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host "📦 Đang cài đặt Python 3.13 qua winget..."
        winget install --id Python.Python.3.13 --exact --silent --accept-package-agreements --accept-source-agreements
        $PythonExe = Find-PythonExe
    }
    if (-not $PythonExe) {
        throw "Không tìm thấy Python >= 3.10. Hãy cài Python 3.10+ hoặc chạy lại với tham số -InstallDeps."
    }
}

$PyScriptsDir = Join-Path (Split-Path -Parent $PythonExe) "Scripts"
$UserScriptsDir = & $PythonExe -c "import sysconfig; print(sysconfig.get_path('scripts', 'nt_user'))" 2>$null
if ($UserScriptsDir) { $UserScriptsDir = $UserScriptsDir.Trim() }

Write-Host "🐍 Python: $PythonExe"
Add-ToUserPath (Split-Path -Parent $PythonExe)
Add-ToUserPath $PyScriptsDir
if ($UserScriptsDir -and (Test-Path $UserScriptsDir)) { Add-ToUserPath $UserScriptsDir }

$FfmpegBinDir = Join-Path $env:LOCALAPPDATA "Programs\ffmpeg\bin"
if (Test-Path $FfmpegBinDir) { Add-ToUserPath $FfmpegBinDir }

if ($InstallDeps) {
    if (-not (Get-Command aria2c -ErrorAction SilentlyContinue) -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host "📦 Đang cài đặt aria2 qua winget..."
        winget install --id aria2.aria2 --exact --silent --accept-package-agreements --accept-source-agreements
    }
    Write-Host "📦 Đang cài đặt yt-dlp..."
    & $PythonExe -m pip install --upgrade yt-dlp
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -and -not (Test-Path (Join-Path $FfmpegBinDir "ffmpeg.exe"))) {
        Write-Host "📦 Đang cài đặt ffmpeg (qua imageio-ffmpeg)..."
        & $PythonExe -m pip install imageio-ffmpeg
        $ffSrc = & $PythonExe -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"
        New-Item -ItemType Directory -Force -Path $FfmpegBinDir | Out-Null
        Copy-Item -LiteralPath $ffSrc -Destination (Join-Path $FfmpegBinDir "ffmpeg.exe") -Force
        Add-ToUserPath $FfmpegBinDir
    }
}

Write-Host "📦 Đang cài đặt gói Python AriaDM..."
$hasSetuptools = & $PythonExe -c "import importlib.util; print(int(importlib.util.find_spec('setuptools') is not None))" 2>$null
if ($hasSetuptools.Trim() -ne "1") {
    & $PythonExe -m pip install setuptools
}
if ($Editable) {
    & $PythonExe -m pip install --no-deps --no-build-isolation -e $ScriptDir
} else {
    & $PythonExe -m pip install --no-deps --no-build-isolation $ScriptDir
}
if ($LASTEXITCODE -ne 0) { throw "pip install AriaDM thất bại." }

# Tính Extension ID cố định từ manifest.json ("key") hoặc đường dẫn
$ExtDir = Join-Path $ScriptDir "extension"
$ExtId = & $PythonExe -c @"
import base64, hashlib, json, os, sys
ext_dir = sys.argv[1]
mf = os.path.join(ext_dir, 'manifest.json')
raw = None
if os.path.isfile(mf):
    key = json.load(open(mf, encoding='utf-8')).get('key')
    if isinstance(key, str) and key.strip():
        raw = base64.b64decode(key.strip())
if raw is None:
    raw = os.path.realpath(ext_dir).encode('utf-16le')
d = hashlib.sha256(raw).hexdigest()[:32]
print(''.join(chr(ord('a') + int(c, 16)) for c in d))
"@ $ExtDir
$ExtId = $ExtId.Trim()

# Tạo Native Messaging Host wrapper (.cmd) & manifest JSON
$NmDir = Join-Path $env:LOCALAPPDATA "ariadm\native-host"
New-Item -ItemType Directory -Force -Path $NmDir | Out-Null

$NativeHostPy = Join-Path $ScriptDir "daemon\native_host.py"
$NativeHostCmd = Join-Path $NmDir "ariadm-native-host.cmd"
$CmdBody = "@echo off`r`n`"$PythonExe`" `"$NativeHostPy`" %*`r`n"
[System.IO.File]::WriteAllText($NativeHostCmd, $CmdBody, [System.Text.Encoding]::ASCII)

$NmJsonPath = Join-Path $NmDir "com.ariadm.daemon.json"
& $PythonExe -c @"
import json, os, sys
cmd_path, ext_id, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
origins = [f'chrome-extension://{ext_id}/']
for item in os.environ.get('ARIADM_ALLOWED_EXTENSIONS', '').split(','):
    cid = item.strip().lower()
    if cid:
        url = f'chrome-extension://{cid}/'
        if url not in origins:
            origins.append(url)
payload = {
    'name': 'com.ariadm.daemon',
    'description': 'AriaDM Local Daemon Auto-Start Host',
    'path': cmd_path,
    'type': 'stdio',
    'allowed_origins': origins,
}
with open(out_path, 'w', encoding='utf-8') as f:
    json.dump(payload, f, indent=2)
"@ $NativeHostCmd $ExtId $NmJsonPath

# Đăng ký Native Messaging Host trong HKCU cho Edge / Chrome / Brave / Chromium / CocCoc
$RegPaths = @(
    "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.ariadm.daemon",
    "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.ariadm.daemon",
    "HKCU:\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.ariadm.daemon",
    "HKCU:\Software\Chromium\NativeMessagingHosts\com.ariadm.daemon",
    "HKCU:\Software\CocCoc\Browser\NativeMessagingHosts\com.ariadm.daemon"
)
foreach ($rp in $RegPaths) {
    New-Item -Path $rp -Force | Out-Null
    Set-ItemProperty -Path $rp -Name "(Default)" -Value $NmJsonPath
}
Write-Host "🔌 Đã đăng ký Native Messaging Host (Extension ID: $ExtId)" -ForegroundColor Green

# Tạo thư mục chứa cấu hình mặc định nếu chưa có và tối ưu sẵn player
$CfgDir = Join-Path $env:APPDATA "ariadm"
New-Item -ItemType Directory -Force -Path $CfgDir | Out-Null

# Tùy chọn đăng ký tự khởi động cùng Windows (Startup folder shortcut hoặc Task Scheduler)
if ($AutoStartTask) {
    $StartupDir = [Environment]::GetFolderPath("Startup")
    $VbsPath = Join-Path $NmDir "start-ariadm-daemon.vbs"
    $DaemonPy = Join-Path $ScriptDir "daemon\server.py"
    $PythonW = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
    if (-not (Test-Path $PythonW)) { $PythonW = $PythonExe }
    $VbsBody = "Set WshShell = CreateObject(""WScript.Shell"")`r`nWshShell.Run """"""$PythonW"""" """"$DaemonPy"""""", 0, False`r`n"
    [System.IO.File]::WriteAllText($VbsPath, $VbsBody, [System.Text.Encoding]::UTF8)
    Copy-Item -LiteralPath $VbsPath -Destination (Join-Path $StartupDir "AriaDM-Daemon.vbs") -Force
    Write-Host "⏰ Đã thêm AriaDM Daemon vào Startup Windows." -ForegroundColor Green
}

if (-not $NoStartDaemon) {
    Write-Host "▶ Đang khởi chạy/kiểm tra AriaDM Daemon (127.0.0.1:8899)..."
    & $PythonExe -c "import sys; sys.path.insert(0, r'$ScriptDir'); from cli import daemon_ctl; print(daemon_ctl.ensure_daemon_running())"
}

Write-Host ""
Write-Host "✅ Cài đặt AriaDM hoàn tất!" -ForegroundColor Green
Write-Host "👉 Kiểm tra môi trường : ariadm doctor"
Write-Host "👉 Tải bằng CLI        : ariadm `"<URL>`""
Write-Host "👉 Cài Extension       : Mở edge://extensions hoặc chrome://extensions -> bật Developer mode -> Load unpacked -> chọn:"
Write-Host "                         $ExtDir"

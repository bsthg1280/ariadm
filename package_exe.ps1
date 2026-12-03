<#
.SYNOPSIS
    Đóng gói AriaDM thành các file .exe độc lập (PyInstaller) + gói phân phối .zip & .exe tự giải nén (7z SFX).
#>
[CmdletBinding()]
param(
    [switch]$IncludePlaywright,
    [switch]$ExcludeTools
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $ScriptDir "dist"
$BundleDir = Join-Path $DistDir "AriaDM"

$PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PythonExe -or $PythonExe -like "*\WindowsApps\python*" -or $PythonExe -like "C:\Python315*") {
    $localPy = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($localPy) { $PythonExe = $localPy.FullName }
}
if (-not $PythonExe) { throw "Không tìm thấy Python 3.13." }

$hasPyInstaller = & $PythonExe -c "import importlib.util; print(int(importlib.util.find_spec('PyInstaller') is not None))" 2>$null
if ($hasPyInstaller.Trim() -ne "1") {
    Write-Host "📦 Đang cài đặt PyInstaller..." -ForegroundColor Cyan
    & $PythonExe -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "Cài đặt PyInstaller thất bại." }
}

if (Test-Path $BundleDir) { Remove-Item -Recurse -Force $BundleDir }
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

$env:ARIADM_INCLUDE_PLAYWRIGHT = if ($IncludePlaywright) { "1" } else { "0" }
Write-Host "🔨 Đang build bộ file .exe bằng PyInstaller..." -ForegroundColor Cyan
Push-Location $ScriptDir
try {
    & $PythonExe -m PyInstaller --noconfirm --clean "$ScriptDir\ariadm.spec"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build thất bại." }
} finally {
    Pop-Location
    Remove-Item Env:ARIADM_INCLUDE_PLAYWRIGHT -ErrorAction SilentlyContinue
}

# Copy WebExtension & tài liệu vào dist\AriaDM\
Copy-Item -Path (Join-Path $ScriptDir "extension") -Destination (Join-Path $BundleDir "extension") -Recurse -Force
foreach ($doc in @("README.md", "CHANGELOG.md", "LICENSE")) {
    $srcDoc = Join-Path $ScriptDir $doc
    if (Test-Path $srcDoc) { Copy-Item -LiteralPath $srcDoc -Destination (Join-Path $BundleDir $doc) -Force }
}

# Copy aria2c.exe & ffmpeg.exe vào dist\AriaDM\bin\ để chạy độc lập trên máy khác
if (-not $ExcludeTools) {
    $BinDir = Join-Path $BundleDir "bin"
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    $toolCandidates = @(
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\aria2c.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\ffmpeg\bin\ffmpeg.exe"),
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\ffmpeg.exe")
    )
    foreach ($tc in $toolCandidates) {
        if (Test-Path $tc) {
            $item = Get-Item $tc -Force
            if ($item.Target) { $tc = $item.Target }
            $destTool = Join-Path $BinDir ([System.IO.Path]::GetFileName($tc))
            if (-not (Test-Path $destTool)) {
                Copy-Item -LiteralPath $tc -Destination $destTool -Force
            }
        }
    }
}

# Tạo script install-exe.ps1 bên trong dist\AriaDM\ (cài từ bản .exe, không cần Python)
$InstallExePs1 = @'
<#
.SYNOPSIS
    Cài đặt bản AriaDM .exe độc lập: thêm PATH, đăng ký Native Messaging Host .exe & Startup.
#>
[CmdletBinding()]
param(
    [switch]$AutoStartTask,
    [switch]$NoStartDaemon
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BinDir = Join-Path $AppDir "bin"
$ExtDir = Join-Path $AppDir "extension"
$HostExe = Join-Path $AppDir "ariadm-native-host.exe"
$DaemonBgExe = Join-Path $AppDir "ariadm-daemon-bg.exe"

function Add-ToUserPath([string]$DirPath) {
    if (-not (Test-Path $DirPath)) { return }
    $norm = $DirPath.TrimEnd("\").ToLowerInvariant()
    $cur = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($cur) { $parts = $cur -split ";" | Where-Object { $_ -and $_.Trim() -ne "" } }
    if (-not ($parts | Where-Object { $_.TrimEnd("\").ToLowerInvariant() -eq $norm })) {
        [Environment]::SetEnvironmentVariable("Path", (($parts + $DirPath) -join ";"), "User")
        $env:Path = "$DirPath;$env:Path"
        Write-Host "  + Đã thêm vào User PATH: $DirPath" -ForegroundColor DarkGray
    }
}

Add-ToUserPath $AppDir
Add-ToUserPath $BinDir

# Tính Extension ID từ extension\manifest.json ("key")
$manifest = Get-Content (Join-Path $ExtDir "manifest.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$der = [Convert]::FromBase64String($manifest.key.Trim())
$hash = [System.Security.Cryptography.SHA256]::Create().ComputeHash($der)
$hex = -join ($hash[0..15] | ForEach-Object { $_.ToString("x2") })
$ExtId = -join ($hex.ToCharArray() | ForEach-Object { [char]([int][char]'a' + [Convert]::ToInt32($_, 16)) })

$NmDir = Join-Path $env:LOCALAPPDATA "ariadm\native-host"
New-Item -ItemType Directory -Force -Path $NmDir | Out-Null
$NmJsonPath = Join-Path $NmDir "com.ariadm.daemon.json"
$nmObj = [ordered]@{
    name = "com.ariadm.daemon"
    description = "AriaDM Local Daemon Auto-Start Host"
    path = $HostExe
    type = "stdio"
    allowed_origins = @("chrome-extension://$ExtId/")
}
$nmObj | ConvertTo-Json -Depth 4 | Set-Content -Path $NmJsonPath -Encoding UTF8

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

if ($AutoStartTask) {
    $StartupDir = [Environment]::GetFolderPath("Startup")
    $VbsPath = Join-Path $StartupDir "AriaDM-Daemon.vbs"
    $VbsBody = "Set WshShell = CreateObject(""WScript.Shell"")`r`nWshShell.Run """"""$DaemonBgExe"""""", 0, False`r`n"
    [System.IO.File]::WriteAllText($VbsPath, $VbsBody, [System.Text.Encoding]::UTF8)
}

if (-not $NoStartDaemon) {
    Start-Process -FilePath $DaemonBgExe -WorkingDirectory $AppDir -WindowStyle Hidden
}

Write-Host "✅ Đã cài đặt bản .exe AriaDM (Extension ID: $ExtId)" -ForegroundColor Green
Write-Host "👉 Tải Extension unpacked từ: $ExtDir"
'@
[System.IO.File]::WriteAllText((Join-Path $BundleDir "install-exe.ps1"), $InstallExePs1, [System.Text.Encoding]::UTF8)

# Đóng gói thành ZIP và 7z SFX (.exe tự giải nén)
$SevenZip = "C:\Program Files\7-Zip\7z.exe"
$SevenZipSfx = "C:\Program Files\7-Zip\7z.sfx"
$ZipOut = Join-Path $DistDir "AriaDM-2.1.0-win64-exe.zip"
$SfxOut = Join-Path $DistDir "AriaDM-2.1.0-win64-sfx.exe"

if (Test-Path $ZipOut) { Remove-Item -Force $ZipOut }
if (Test-Path $SfxOut) { Remove-Item -Force $SfxOut }

if (Test-Path $SevenZip) {
    Write-Host "🗜️  Đang nén AriaDM-2.1.0-win64-exe.zip..." -ForegroundColor Cyan
    & $SevenZip a -tzip $ZipOut $BundleDir -mx=7 | Out-Null
    if (Test-Path $SevenZipSfx) {
        Write-Host "📦 Đang tạo file tự giải nén đơn AriaDM-2.1.0-win64-sfx.exe..." -ForegroundColor Cyan
        $Tmp7z = Join-Path $env:TEMP "ariadm-sfx-payload.7z"
        if (Test-Path $Tmp7z) { Remove-Item -Force $Tmp7z }
        & $SevenZip a -t7z $Tmp7z $BundleDir -mx=7 | Out-Null
        $sfxBytes = [System.IO.File]::ReadAllBytes($SevenZipSfx)
        $arcBytes = [System.IO.File]::ReadAllBytes($Tmp7z)
        $outStream = [System.IO.File]::Create($SfxOut)
        try {
            $outStream.Write($sfxBytes, 0, $sfxBytes.Length)
            $outStream.Write($arcBytes, 0, $arcBytes.Length)
        } finally {
            $outStream.Dispose()
        }
        Remove-Item -Force $Tmp7z -ErrorAction SilentlyContinue
    }
} else {
    Compress-Archive -Path $BundleDir -DestinationPath $ZipOut -CompressionLevel Optimal
}

Write-Host ""
Write-Host "✅ Đóng gói .exe hoàn tất!" -ForegroundColor Green
Get-ChildItem $BundleDir -Filter "*.exe" | Select-Object Name, Length | Format-Table -AutoSize
Get-ChildItem $DistDir -File | Select-Object Name, Length | Format-Table -AutoSize

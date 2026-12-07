# 把工作副本同步到「上传用」的 GF 副本，并把打包好的 EXE 一起带上。
#
#   .\tool\sync_upload.ps1
#   .\tool\sync_upload.ps1 -Work D:\music\OPMMIDI-RT -Upload D:\gf\OPMMIDI-RT
#
# 做的事：
#   1. 从工作副本 fast-forward GF（GF 里不要有本地改动）
#   2. 把 dist\*.exe 复制到 GF\dist\（dist/ 在 .gitignore 里，不会被提交）
#   3. 打印 SHA256，方便贴到 Release 说明里
param(
    [string]$Work = "D:\music\OPMMIDI-RT",
    [string]$Upload = "D:\gf\OPMMIDI-RT"
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path $Work)) { throw "工作副本不存在: $Work" }
if (-not (Test-Path $Upload)) { throw "上传副本不存在: $Upload" }

# --- 1. 同步代码 ---
Push-Location $Upload
try {
    git remote get-url work *> $null
    if ($LASTEXITCODE -ne 0) { git remote add work $Work | Out-Null }
    git fetch -q work
    $behind = [int](git rev-list --count "HEAD..work/master")
    if ($behind -gt 0) {
        git merge --ff-only work/master | Out-Null
        Write-Host "同步 $behind 个提交" -ForegroundColor Cyan
    } else {
        Write-Host "代码已是最新" -ForegroundColor DarkGray
    }
    $dirty = git status --porcelain
    if ($dirty) {
        Write-Host "注意：上传副本里有未提交改动（不耽误打包，但推送前要处理）" -ForegroundColor Yellow
        $dirty | ForEach-Object { Write-Host "  $_" }
    }
} finally {
    Pop-Location
}

# --- 2. 带 EXE ---
$srcDist = Join-Path $Work "dist"
$dstDist = Join-Path $Upload "dist"
if (-not (Test-Path $srcDist)) {
    Write-Host "没有 dist\，先跑 build_exe.ps1 / build_exe_ui.ps1" -ForegroundColor Yellow
    exit 0
}
New-Item -ItemType Directory -Force -Path $dstDist | Out-Null
$exes = Get-ChildItem $srcDist -Filter *.exe -File
if (-not $exes) {
    Write-Host "dist\ 里没有 EXE" -ForegroundColor Yellow
    exit 0
}
$exes | Copy-Item -Destination $dstDist -Force

# --- 3. 哈希 ---
Write-Host ""
Write-Host "上传副本: $dstDist" -ForegroundColor Cyan
Get-ChildItem $dstDist -Filter *.exe -File | ForEach-Object {
    $mb = [math]::Round($_.Length / 1MB, 1)
    $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash
    Write-Host ("  {0,-18} {1,5} MB" -f $_.Name, $mb)
    Write-Host ("  SHA256 {0}" -f $hash) -ForegroundColor DarkGray
}

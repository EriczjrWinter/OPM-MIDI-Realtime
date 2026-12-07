param([string]$Name = "OPM-RT-UI")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) { python -m pip install -q pyinstaller }

Write-Host "构建 $Name (--windowed)…"
python -m PyInstaller --noconfirm --clean --onefile --windowed --name $Name `
  --add-binary "opm.dll;." `
  --add-binary "ssg.dll;." `
  --add-data "fonts;fonts" `
  --add-data "FB01_GM_v7.opm;." `
  --add-data "FB01_GM_v4.opm;." `
  --add-data "NECOPN_GM.opm;." `
  --add-data "TOUHOU_GM.opm;." `
  --add-data "TOUHOU_PC98.opm;." `
  --collect-all sounddevice `
  --hidden-import oki_core `
  --hidden-import oki_source `
  ui_visualizer.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败" }

$exe = Join-Path $PSScriptRoot "dist\$Name.exe"
$mb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "完成: $exe ($mb MB)"

$ErrorActionPreference = 'Stop'
$Root = Resolve-Path (Join-Path $PSScriptRoot '../..')
Set-Location $Root
python -m pip install -r requirements-lock.txt
python -m pip install pyinstaller==6.19.0
python -m PyInstaller --noconfirm --clean packaging/windows/AUTO-AI-APP.spec
Write-Host 'Build output: dist/AUTO-AI-APP.exe'

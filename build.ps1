$ErrorActionPreference = "Stop"

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Virtual environment interpreter not found: $python"
}

$html = Join-Path $PSScriptRoot "design\transfer-ui.html"
$js = Join-Path $PSScriptRoot "design\app.js"
$icon = Join-Path $PSScriptRoot "design\icon.ico"
$dist = Join-Path $PSScriptRoot "dist"
$work = Join-Path $env:TEMP "cdgxfer_build"

& $python -m pip install --disable-pip-version-check pyinstaller
& $python -m PyInstaller --noconfirm --clean --onefile --noconsole `
    --name CDGFileTransfer `
    --icon "$icon" `
    --hidden-import webview.platforms.edgechromium `
    --collect-all webview `
    --add-data "$html;design" `
    --add-data "$js;design" `
    --distpath $dist `
    --workpath $work `
    --specpath $work `
    (Join-Path $PSScriptRoot "main.py")

Write-Host "package complete: $dist\CDGFileTransfer.exe"

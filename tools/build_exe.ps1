# Build the standalone Windows x64 meme3d-studio.exe (PyInstaller one-file).
# Usage (from the repository root, in PowerShell):
#   powershell -ExecutionPolicy Bypass -File tools\build_exe.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = if (Test-Path '.venv\Scripts\python.exe') { '.venv\Scripts\python.exe' } else { 'python' }
& $py -m pip install -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
$data = (Resolve-Path 'static').Path + ';static'
& $py -m PyInstaller --noconfirm --clean --onefile --name meme3d-studio `
  --distpath (Join-Path $root 'dist') --workpath (Join-Path $root 'build') --specpath (Join-Path $root 'build') `
  --add-data $data `
  --collect-all bambu3mf --collect-all lib3mf `
  --collect-submodules uvicorn --collect-submodules fastapi `
  --collect-submodules starlette --collect-submodules pydantic --collect-submodules multipart `
  app.py
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
Write-Host "Built: $(Join-Path $root 'dist\meme3d-studio.exe')"

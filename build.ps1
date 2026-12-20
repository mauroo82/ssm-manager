# Official builds always use the dedicated CLEAN venv .venv-build (only
# requirements.txt installed), whatever venv is active in the terminal:
# PyInstaller bundles optional packages it finds, so dev tools must never be
# in the build environment. Create it once with:
#   py -3.14 -m venv .venv-build
#   .venv-build\Scripts\python.exe -m pip install -r requirements.txt
$python = Join-Path $PSScriptRoot ".venv-build\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Build venv not found: $python" -ForegroundColor Red
    Write-Host "Create it with: py -3.14 -m venv .venv-build; .venv-build\Scripts\python.exe -m pip install -r requirements.txt" -ForegroundColor Red
    exit 1
}

# Refuse to build from a polluted / outdated environment (extra packages,
# wrong pinned versions, Python older than 3.14).
Write-Host "Checking build environment..." -ForegroundColor Yellow
& $python check_build_env.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "Build environment check failed. Aborting." -ForegroundColor Red
    exit 1
}

# Clean previous build artifacts
Write-Host "Cleaning build, dist and installer folders..." -ForegroundColor Yellow
if (Test-Path "build")     { Remove-Item -Recurse -Force "build" }
if (Test-Path "dist")      { Remove-Item -Recurse -Force "dist" }
if (Test-Path "installer") { Remove-Item -Recurse -Force "installer" }

# Build exe with PyInstaller (run as a module of the build venv's Python)
# --exclude-module pythonnet._pyinstaller: pythonnet >= 3.2 ships its own
# PyInstaller hook package; "--collect-all pythonnet" would otherwise bundle it,
# and its "import PyInstaller.utils.hooks" drags PyInstaller itself (plus
# altgraph, pefile, pywin32-ctypes) into the exe. The hook is build-time only.
# PyInstaller then logs "ERROR: Hidden import 'pythonnet._pyinstaller.hook-clr'
# not found": expected and harmless (the build continues normally).
Write-Host "Building exe with PyInstaller..." -ForegroundColor Yellow
& $python -m PyInstaller --onedir --noconsole `
  --collect-all pythonnet `
  --collect-all clr_loader `
  --exclude-module pythonnet._pyinstaller `
  --add-data "static/css;static/css" `
  --add-data "static/js;static/js" `
  --add-data "static/vendor;static/vendor" `
  --add-data "templates;templates" `
  --add-data "image;image" `
  --add-data "icon.ico;." `
  --icon=icon.ico `
  --name="SSM Manager" `
  --clean app.py

if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller failed. Aborting." -ForegroundColor Red
    exit 1
}

# Build installer with Inno Setup
Write-Host "Building installer with Inno Setup..." -ForegroundColor Yellow
$iscc = "C:\Users\mauro\AppData\Local\Programs\Inno Setup 6\ISCC.exe"
& $iscc installer.iss

if ($LASTEXITCODE -ne 0) {
    Write-Host "Inno Setup failed." -ForegroundColor Red
    exit 1
}

$exeName = "SSM-Manager-v2.12-setup.exe"
$exePath = "installer\$exeName"
$sbomName = "sbom.cdx.json"
$sbomPath = "installer\$sbomName"

# Generate the SBOM (CycloneDX) of what is actually bundled in the exe and
# check every component against OSV.dev. Mandatory for every build/release.
# Exit code 2 = known vulnerabilities: the build is stopped so a vulnerable
# release cannot be published by mistake (OSV offline only prints a warning).
Write-Host "Generating SBOM and checking vulnerabilities..." -ForegroundColor Yellow
# Must run with the SAME Python that ran PyInstaller (file -> package mapping).
& $python generate_sbom.py --installer $exePath --output $sbomPath --check-vulns
if ($LASTEXITCODE -eq 2) {
    Write-Host "Known vulnerabilities in bundled components (see above). Aborting." -ForegroundColor Red
    exit 1
}
if ($LASTEXITCODE -ne 0) {
    Write-Host "SBOM generation failed. Aborting." -ForegroundColor Red
    exit 1
}

# Generate SHA-256 checksums for the installer and the SBOM.
# Written as UTF-8 WITHOUT BOM and with LF line endings, so the file also
# verifies with "sha256sum -c checksums.txt" on Linux/macOS.
$hash     = (Get-FileHash $exePath -Algorithm SHA256).Hash.ToLower()
$sbomHash = (Get-FileHash $sbomPath -Algorithm SHA256).Hash.ToLower()
$checksums = "$hash  $exeName`n$sbomHash  $sbomName`n"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $PWD "installer\checksums.txt"), $checksums, $utf8NoBom)
Write-Host "Checksums written to installer\checksums.txt" -ForegroundColor Cyan
Write-Host "SHA-256 installer: $hash" -ForegroundColor Cyan
Write-Host "SHA-256 SBOM:      $sbomHash" -ForegroundColor Cyan

Write-Host "Done! Installer ready in: installer\SSM-Manager-v2.12-setup.exe" -ForegroundColor Green

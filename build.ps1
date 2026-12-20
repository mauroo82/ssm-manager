# Clean previous build artifacts
Write-Host "Cleaning build, dist and installer folders..." -ForegroundColor Yellow
if (Test-Path "build")     { Remove-Item -Recurse -Force "build" }
if (Test-Path "dist")      { Remove-Item -Recurse -Force "dist" }
if (Test-Path "installer") { Remove-Item -Recurse -Force "installer" }

# Build exe with PyInstaller
Write-Host "Building exe with PyInstaller..." -ForegroundColor Yellow
pyinstaller --onedir --noconsole `
  --collect-all pythonnet `
  --collect-all clr_loader `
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
python generate_sbom.py --installer $exePath --output $sbomPath --check-vulns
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

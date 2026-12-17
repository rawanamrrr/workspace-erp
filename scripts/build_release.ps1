# Build a DigiSpace installer for sending to clients.
#   1. Raise APP_VERSION in textile_pos\version.py (e.g. 1.0.0 -> 1.0.1)
#   2. From the project folder:  powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1
# Output: installer_output\DigiSpace-Setup-<version>.exe, plus its size and SHA-256 fingerprint.
# Then upload that file to a new release (tag v<version>) in the private digispace-releases repo.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$py = '.\venv\Scripts\python.exe'
$ver = (& $py -c "from textile_pos.version import APP_VERSION; print(APP_VERSION)").Trim()
Write-Host "Building DigiSpace $ver"

$env:DJANGO_SETTINGS_MODULE = 'textile_pos.production_settings'
& $py manage.py collectstatic --noinput | Out-Null
& $py -m PyInstaller textile_pos.spec --noconfirm
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
Remove-Item -Recurse -Force 'dist\DigiSpace\data' -ErrorAction SilentlyContinue
$leak = Get-ChildItem dist\DigiSpace -Recurse -Include *.sqlite3*, *.pem, .env, *private_key* -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notmatch '\\certifi\\' }
if ($leak) { throw "Private files found in the build: $($leak.FullName -join ', ')" }

$iscc = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
if (-not (Test-Path $iscc)) { $iscc = 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe' }
& $iscc "/DAppVer=$ver" installer.iss
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }

$file = Get-Item "installer_output\DigiSpace-Setup-$ver.exe"
$sha = (Get-FileHash $file.FullName -Algorithm SHA256).Hash.ToLower()
Write-Host ""
Write-Host "Done: $($file.FullName)"
Write-Host "Version: $ver"
Write-Host "Size:    $($file.Length) bytes"
Write-Host "SHA-256: $sha"
Write-Host "Upload it to a new release with tag v$ver in the digispace-releases repo."

param([string]$InstallDirectory)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    Push-Location (Join-Path $projectRoot 'frontend')
    try {
        if (Test-Path -LiteralPath 'node_modules/typescript/bin/tsc') {
            node node_modules/typescript/bin/tsc --noEmit
            if ($LASTEXITCODE -ne 0) { throw 'Frontend type check failed.' }
            node node_modules/vite/bin/vite.js build
            if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
        } elseif (-not ((Test-Path -LiteralPath 'dist/index.html') -and (Test-Path -LiteralPath 'dist/.vite/manifest.json'))) {
            throw 'The built frontend and its Vite manifest are required.'
        }
    } finally {
        Pop-Location
    }
    python -m PyInstaller --noconfirm UPM.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
    python packaging/verify_release.py
    if ($LASTEXITCODE -ne 0) { throw "Release verification failed with exit code $LASTEXITCODE" }
    if ($InstallDirectory) {
        python packaging/install_release.py dist/UnifiedPeripheralManager $InstallDirectory
        if ($LASTEXITCODE -ne 0) { throw "Installing the release failed with exit code $LASTEXITCODE" }
    }
} finally {
    Pop-Location
}

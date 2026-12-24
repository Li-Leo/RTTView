param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -c "import platform, struct, sys; sys.exit(0 if sys.platform == 'win32' and platform.machine().lower() == 'amd64' and struct.calcsize('P') == 8 else 'Use Windows x64 Python.')"
    if ($LASTEXITCODE -ne 0) {
        throw "Windows x64 Python is required."
    }
    & $Python -m PyInstaller --noconfirm --clean --onefile --windowed --noupx `
        --name RTTView --specpath build --workpath build/work --distpath dist rttview.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }
    Get-Item -LiteralPath ".\dist\RTTView.exe"
}
finally {
    Pop-Location
}

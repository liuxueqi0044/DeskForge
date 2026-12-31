param([string]$Python = "python", [string]$Work = "$PSScriptRoot\build", [switch]$Package, [switch]$SkipNative)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $Work = [IO.Path]::GetFullPath($Work)
    New-Item -ItemType Directory -Path $Work -Force | Out-Null
    if (!$SkipNative) {
        & "$PSScriptRoot\lab\build.ps1"
        $target = Join-Path $Work 'native-target'
        & cargo build --locked --release --manifest-path 'native\Cargo.toml' --target-dir $target
        if ($LASTEXITCODE) { throw 'Rust build failed' }
        Copy-Item -LiteralPath "$target\release\deskforge-native.exe" -Destination '.\bin\' -Force
    }
    if ($Package) {
        & $Python -m PyInstaller --noconfirm --clean --onedir --noupx --name DeskForge --paths $PSScriptRoot --add-data "$PSScriptRoot\deskforge\lab.json;deskforge" --copy-metadata mcp --distpath "$Work\dist" --workpath "$Work\pyi" --specpath "$Work" --log-level WARN 'deskforge\__main__.py'
        if ($LASTEXITCODE) { throw 'Package build failed' }
        New-Item -ItemType Directory "$Work\dist\DeskForge\bin" -Force | Out-Null
        Copy-Item -Path '.\bin\*.exe' -Destination "$Work\dist\DeskForge\bin" -Force
        if (Test-Path '.\README.md') { Copy-Item -LiteralPath '.\README.md' -Destination "$Work\dist\DeskForge\" -Force }
    }
} finally { Pop-Location }


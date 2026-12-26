param([switch]$Versioned)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
uv sync --locked --inexact
if ($LASTEXITCODE) {throw "Dependency sync failed"}
$version = & .venv/Scripts/python -c "import sys;sys.path.insert(0,'src');from tripet import __version__;print(__version__)"
if ($LASTEXITCODE -or !$version) {throw 'No version'}
$dist = if ($Versioned) { "dist/TriPet-v$version" } else { "dist" }
if (Test-Path -LiteralPath "$dist/TriPet") {throw "Build output exists. Archive it or use a clean workspace."}
$root = $PWD.Path
& .venv/Scripts/pyinstaller --distpath $dist --workpath "build/$version" --specpath "build/$version" --onedir --windowed --name TriPet --paths "$root/src" --icon "$root/src/tripet/assets/dragon.png" --add-data "$root/src/tripet/assets:tripet/assets" --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PIL --exclude-module numpy --exclude-module pytest --log-level WARN src/tripet/main.py
if ($LASTEXITCODE) {throw "PyInstaller failed"}

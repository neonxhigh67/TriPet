$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:PYTHONUTF8='1'
$env:QT_QPA_PLATFORM='windows:fontengine=gdi'
$env:QT_SCREEN_SCALE_FACTORS='1.5;1.5'
uv lock --check
if ($LASTEXITCODE) {throw 'Lock file out of date'}
uv sync --locked --inexact --group art
if ($LASTEXITCODE) {throw 'Dependency sync failed'}
& .venv/Scripts/ruff check src tests scripts
if ($LASTEXITCODE) {throw 'Ruff check failed'}
& .venv/Scripts/python -m pytest -q --tb=short
if ($LASTEXITCODE) {throw 'Tests failed'}
& .venv/Scripts/python scripts/audit_release.py
if ($LASTEXITCODE) {throw 'Release tree audit failed'}

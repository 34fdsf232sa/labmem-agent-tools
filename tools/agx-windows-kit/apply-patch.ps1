<#
.SYNOPSIS
    Apply the LabMem AGX Windows enhancement patch and overlay onto upstream xsser/agx.
.EXAMPLE
    pwsh -NoProfile -ExecutionPolicy Bypass -File tools/agx-windows-kit/apply-patch.ps1 -Test -Build
#>
[CmdletBinding()]
param(
    [string]$TargetDir = ".\agx-upstream",
    [string]$BaseCommit = "cf9a046",
    [switch]$Test,
    [switch]$Build
)

$ErrorActionPreference = 'Stop'
$kitDir = $PSScriptRoot
$patchFile = Join-Path $kitDir 'patches\agx-labmem.patch'

if (-not (Test-Path $patchFile)) {
    throw "Patch file not found: $patchFile"
}

if (-not (Test-Path $TargetDir)) {
    Write-Host "Cloning https://github.com/xsser/agx.git into $TargetDir ..."
    git clone https://github.com/xsser/agx.git $TargetDir
    if ($LASTEXITCODE -ne 0) { throw "git clone failed" }
}

Push-Location $TargetDir
try {
    $status = git status --porcelain
    if ($status) {
        throw "Target repository '$TargetDir' has uncommitted changes. Please clean or use a fresh path."
    }

    git checkout $BaseCommit
    if ($LASTEXITCODE -ne 0) { throw "git checkout $BaseCommit failed" }

    Write-Host "Checking patch $patchFile ..."
    git apply --check $patchFile
    if ($LASTEXITCODE -ne 0) { throw "git apply --check failed" }

    git apply $patchFile
    if ($LASTEXITCODE -ne 0) { throw "git apply failed" }

    Write-Host "Copying overlay modules, tests, and Windows scripts ..."
    Copy-Item (Join-Path $kitDir 'overlay\src\*') '.\src\' -Force
    Copy-Item (Join-Path $kitDir 'overlay\tests\*') '.\tests\' -Force

    foreach ($name in @('windows_autostart.py', 'start_windows.ps1', 'stop_windows.ps1')) {
        Copy-Item (Join-Path $kitDir "windows\$name") ".\scripts\$name" -Force
    }
    foreach ($name in @('start-agx.cmd', 'stop-agx.cmd', 'login-agx.cmd', 'login-normal-chrome.ps1')) {
        Copy-Item (Join-Path $kitDir "windows\$name") ".\$name" -Force
    }
    Copy-Item (Join-Path $kitDir 'verify\*') '.\scripts\' -Force

    if ($Test) {
        $pyCmd = Get-Command python -ErrorAction SilentlyContinue
        if (-not $pyCmd) { $pyCmd = Get-Command py -ErrorAction SilentlyContinue }
        if (-not $pyCmd) { throw "Python interpreter not found in PATH" }
        Write-Host "Running unit tests ..."
        if ($pyCmd.Name -eq 'py.exe') {
            & $pyCmd.Source -3.11 -X utf8 -B -m unittest discover -s tests
        } else {
            & $pyCmd.Source -X utf8 -B -m unittest discover -s tests
        }
        if ($LASTEXITCODE -ne 0) { throw "Unit tests failed" }
    }

    if ($Build) {
        $pyCmd = Get-Command python -ErrorAction SilentlyContinue
        if (-not $pyCmd) { $pyCmd = Get-Command py -ErrorAction SilentlyContinue }
        if (-not $pyCmd) { throw "Python interpreter not found in PATH" }
        Write-Host "Building standalone bin/agx ..."
        if ($pyCmd.Name -eq 'py.exe') {
            & $pyCmd.Source -3.11 -X utf8 -B scripts/pack.py
        } else {
            & $pyCmd.Source -X utf8 -B scripts/pack.py
        }
        if ($LASTEXITCODE -ne 0) { throw "scripts/pack.py failed" }
    }

    Write-Host "AGX Windows kit applied successfully to $TargetDir."
}
finally {
    Pop-Location
}

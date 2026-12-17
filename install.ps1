# GridKeeper installer for Windows (PowerShell).
#
#   From a clone or a downloaded copy, in PowerShell:
#     powershell -ExecutionPolicy Bypass -File .\install.ps1
#   Without a copy:
#     irm https://raw.githubusercontent.com/gianluca-debiasi/gridkeeper/main/install.ps1 | iex
#
# Installs into %LOCALAPPDATA%\gridkeeper (no admin rights needed), puts `gridkeeper` on your PATH and runs
# the first-time setup. Running it again upgrades the program; the data folder is never touched.
param(
    [string]$Ref = "main",
    [string]$DataDir = "",
    [switch]$NoInit
)
$ErrorActionPreference = "Stop"
$Repo = if ($env:GRIDKEEPER_REPO) { $env:GRIDKEEPER_REPO } else { "https://github.com/gianluca-debiasi/gridkeeper" }

function Say($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

# Python 3.11 or newer, via the py launcher if present
$py = $null
foreach ($v in "3.14", "3.13", "3.12", "3.11") {
    try { & py "-$v" -c "import sys" 2>$null; if ($LASTEXITCODE -eq 0) { $py = @("py", "-$v"); break } } catch {}
}
if (-not $py) {
    try { & python -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>$null; if ($LASTEXITCODE -eq 0) { $py = @("python") } } catch {}
}
if (-not $py) {
    Write-Error "Python 3.11 or newer is needed. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') or: winget install Python.Python.3.13"
}
Say ("Using " + (& $py[0] $py[1..9] --version))

$here = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($here -and (Test-Path "$here\pyproject.toml") -and (Select-String -Quiet 'name = "gridkeeper"' "$here\pyproject.toml")) {
    $src = $here; $constraints = "$here\requirements.txt"
} else {
    $src = "$Repo/archive/$Ref.tar.gz"
    $constraints = $Repo -replace "^https://github.com/", "https://raw.githubusercontent.com/"
    $constraints = "$constraints/$Ref/requirements.txt"
}
Say "Installing from $src"

$prefix = Join-Path $env:LOCALAPPDATA "gridkeeper"
$venv = Join-Path $prefix "venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) {
    Say "Creating a virtual environment in $venv"
    & $py[0] $py[1..9] -m venv $venv
    if ($LASTEXITCODE -ne 0) { Write-Error "Couldn't create the virtual environment." }
}
$vpy = "$venv\Scripts\python.exe"
& $vpy -m pip --isolated --disable-pip-version-check -q install --upgrade pip setuptools
if ($LASTEXITCODE -ne 0) { Write-Error "Couldn't prepare the virtual environment." }
& $vpy -m pip --isolated --disable-pip-version-check -q install --upgrade -c $constraints $src
if ($LASTEXITCODE -ne 0) { Write-Error "Installation failed." }
$gt = "$venv\Scripts\gridkeeper.exe"

# a small bin folder on the user's PATH with only gridkeeper in it
$bin = Join-Path $prefix "bin"
New-Item -ItemType Directory -Force $bin | Out-Null
Set-Content -Encoding ASCII "$bin\gridkeeper.cmd" "@`"$gt`" %*"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not ($userPath -split ";" -contains $bin)) {
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$bin", "User")
    $env:Path = "$env:Path;$bin"
    Say "Added $bin to your PATH (open a new terminal to use it)"
}
Say ("Installed " + (& $gt --version))

$dd = @(); if ($DataDir) { $dd = @("--data-dir", $DataDir) }
if (-not $NoInit) {
    Say "First-time setup"
    & $gt init @dd
    if ($LASTEXITCODE -ne 0) { Write-Error "Setup didn't finish. Run it again with: gridkeeper init $($dd -join ' ')" }
}

Write-Host @"

GridKeeper is installed.
  Start it:   gridkeeper serve $($dd -join ' ')
  Then open:  http://localhost:8080
  Upgrade:    run this installer again.
"@

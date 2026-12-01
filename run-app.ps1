$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# Use an interpreter installed in Windows and exposed through PATH. No Python
# version or installation directory is bundled in this project.
$systemPython = $null
$systemPythonArgs = @()
$systemPythonVersion = $null

# psycopg-binary only ships 64-bit Windows wheels, so a candidate must be
# Python 3.11+ AND 64-bit. Prefer 3.13/3.12 via the launcher, then PATH python.
$probe = "import sys, struct; print('%d.%d' % sys.version_info[:2]); sys.exit(0 if struct.calcsize('P') * 8 == 64 and sys.version_info >= (3, 11) else 1)"
$candidates = @()
$pyLauncher = Get-Command py -ErrorAction SilentlyContinue
if ($pyLauncher) {
    foreach ($v in @('-3.13', '-3.12', '-3.11', '-3')) {
        $candidates += ,@($pyLauncher.Source, @($v))
    }
}
$pythonCommand = Get-Command python -ErrorAction SilentlyContinue
if ($pythonCommand -and $pythonCommand.Source -notmatch '[\\/]WindowsApps[\\/]python\.exe$') {
    $candidates += ,@($pythonCommand.Source, @())
}
foreach ($c in $candidates) {
    $exe = $c[0]; $cArgs = $c[1]
    $candidateVersion = $null
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $candidateVersion = & $exe @cArgs -c $probe 2>$null } catch { $candidateVersion = $null }
    $ErrorActionPreference = $prevEap
    if ($LASTEXITCODE -eq 0 -and $candidateVersion) {
        $systemPython = $exe
        $systemPythonArgs = $cArgs
        $systemPythonVersion = "$candidateVersion".Trim()
        break
    }
}

if (-not $systemPython) {
    Write-Error 'No 64-bit Python 3.11+ found. Install 64-bit Python 3.12 or 3.13 (winget install -e --id Python.Python.3.12), open a new terminal and run this app again.'
}
Write-Host "Using system Python $systemPythonVersion ($systemPython)" -ForegroundColor Cyan

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$venvConfig = Join-Path $PSScriptRoot '.venv\pyvenv.cfg'
$rebuildVenv = -not (Test-Path -LiteralPath $venvPython)

# A Windows virtual environment contains an absolute path to the Python used
# to create it. If the project was copied from another Windows profile, that
# interpreter path can be stale even though .venv\Scripts\python.exe exists.
if (-not $rebuildVenv -and (Test-Path -LiteralPath $venvConfig)) {
    $venvConfigText = [IO.File]::ReadAllText($venvConfig)
    $basePython = $null
    if ($venvConfigText -match '(?im)^\s*executable\s*=\s*(.+?)\s*$') {
        $basePython = $Matches[1].Trim().Trim('"')
    } elseif ($venvConfigText -match '(?im)^\s*home\s*=\s*(.+?)\s*$') {
        $basePython = Join-Path $Matches[1].Trim().Trim('"') 'python.exe'
    }
    if (-not $basePython -or -not (Test-Path -LiteralPath $basePython)) {
        Write-Host "The existing virtual environment refers to an unavailable Python: '$basePython'. Recreating .venv using the system Python." -ForegroundColor Yellow
        $rebuildVenv = $true
    }
}

# Rebuild an existing venv that is 32-bit or older than 3.11 (no psycopg wheels).
if (-not $rebuildVenv) {
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $venvPython -c $probe 2>$null | Out-Null } catch { }
    $ErrorActionPreference = $prevEap
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'The existing virtual environment uses 32-bit or unsupported Python. Recreating .venv.' -ForegroundColor Yellow
        $rebuildVenv = $true
    }
}

if ($rebuildVenv) {
    $venvDirectory = Join-Path $PSScriptRoot '.venv'
    $projectRootFull = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\') + '\'
    $venvDirectoryFull = [IO.Path]::GetFullPath($venvDirectory)
    if (-not $venvDirectoryFull.StartsWith($projectRootFull, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to recreate virtual environment outside the project folder: '$venvDirectoryFull'."
    }
    if (Test-Path -LiteralPath $venvDirectoryFull) {
        Remove-Item -LiteralPath $venvDirectoryFull -Recurse -Force
    }
    Write-Host 'Creating a fresh project virtual environment...' -ForegroundColor Cyan
    & $systemPython @systemPythonArgs -m venv $venvDirectoryFull
    if ($LASTEXITCODE -ne 0) { Write-Error 'Virtual environment setup failed.' }
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Error 'Virtual environment setup failed.'
}

$dependencyLog = Join-Path $PSScriptRoot 'logs\dependency-install.log'
New-Item -ItemType Directory -Path (Split-Path -Parent $dependencyLog) -Force | Out-Null
Write-Host "Installing Python dependencies (details: $dependencyLog)..." -ForegroundColor Cyan
& $venvPython -m pip install --disable-pip-version-check --retries 3 --timeout 30 --find-links (Join-Path $PSScriptRoot 'wheels') -r (Join-Path $PSScriptRoot 'backend\requirements.txt') 2>&1 |
    Tee-Object -FilePath $dependencyLog
$dependencyExitCode = $LASTEXITCODE
if ($dependencyExitCode -ne 0) {
    Write-Host "Dependency installation failed with exit code $dependencyExitCode. Last pip output:" -ForegroundColor Red
    Get-Content -LiteralPath $dependencyLog -Tail 60 | ForEach-Object { Write-Host $_ -ForegroundColor Red }
    throw "Dependency installation failed. See '$dependencyLog' for the complete pip error. Verify internet/package-index access, then rerun run-app.ps1."
}

$configFile = Join-Path $PSScriptRoot 'config/app_config.json'
if (-not (Test-Path -LiteralPath $configFile)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'config/app_config.example.json') -Destination $configFile
    Write-Host 'Created config/app_config.json from config/app_config.example.json. Edit it to configure hosting, database and session settings.' -ForegroundColor Yellow
}

$runScript = Join-Path $PSScriptRoot 'run.py'
& $venvPython $runScript

<#
  Builds the portable "SWIFT Database Installer" folder (by default on the Desktop):
    Start Database Wizard.bat   double-click to open the wizard
    SWIFT-Database-Wizard.ps1   the wizard
    pgtools\                    PostgreSQL client tools (psql, pg_dump, pg_restore + DLLs)
    packages\                   exported database packages
    README.txt

  -WithExport also exports the current database into packages\ using the
  connection in config\app_config.json, so the folder is ready to copy.
#>
param(
    [string]$Destination = (Join-Path ([Environment]::GetFolderPath('Desktop')) 'SWIFT Database Installer'),
    [switch]$WithExport
)
$ErrorActionPreference = 'Stop'
$source = $PSScriptRoot
$appFolder = (Resolve-Path (Join-Path $source '..\..')).Path

$bin = Get-ChildItem 'C:\Program Files\PostgreSQL\*\bin\pg_dump.exe' -ErrorAction SilentlyContinue |
    Sort-Object { [int]($_.Directory.Parent.Name -replace '\D.*$', '0') } -Descending | Select-Object -First 1
if (-not $bin) { throw 'PostgreSQL is not installed in C:\Program Files\PostgreSQL - cannot copy the client tools.' }
$bin = $bin.DirectoryName

New-Item -ItemType Directory -Force -Path $Destination, (Join-Path $Destination 'pgtools'), (Join-Path $Destination 'packages') | Out-Null
Copy-Item -LiteralPath (Join-Path $source 'SWIFT-Database-Wizard.ps1'), (Join-Path $source 'Start Database Wizard.bat'), (Join-Path $source 'README.txt') -Destination $Destination -Force

$tools = 'pg_dump.exe', 'pg_restore.exe', 'psql.exe', 'libpq.dll', 'libssl-3-x64.dll', 'libcrypto-3-x64.dll', 'libintl-9.dll',
         'libiconv-2.dll', 'liblz4.dll', 'libzstd.dll', 'zlib1.dll', 'libwinpthread-1.dll'
foreach ($file in $tools) {
    $path = Join-Path $bin $file
    if (Test-Path -LiteralPath $path) { Copy-Item -LiteralPath $path -Destination (Join-Path $Destination 'pgtools') -Force }
}
# Visual C++ runtime, for target machines that do not have it yet.
foreach ($file in 'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll') {
    $path = Join-Path $env:SystemRoot "System32\$file"
    if (Test-Path -LiteralPath $path) { Copy-Item -LiteralPath $path -Destination (Join-Path $Destination 'pgtools') -Force }
}
# Lets the wizard pre-fill the export page on this computer.
@{ app_folder = $appFolder } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Destination 'wizard-settings.json') -Encoding UTF8
Write-Host "Installer folder ready: $Destination" -ForegroundColor Green

if ($WithExport) {
    $config = Get-Content -LiteralPath (Join-Path $appFolder 'config\app_config.json') -Raw | ConvertFrom-Json
    $url = [string]$config.database.connection_string
    if ($url -notmatch '^postgres(ql)?(\+\w+)?://(?<user>[^:@/]+)(:(?<pw>[^@/]*))?@(?<host>[^:/]+)(:(?<port>\d+))?/(?<db>[^?]+)') {
        throw 'config\app_config.json has no PostgreSQL connection string.'
    }
    $schema = if ($config.database.schema) { [string]$config.database.schema } else { 'public' }
    $port = if ($Matches['port']) { [int]$Matches['port'] } else { 5432 }
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Destination 'SWIFT-Database-Wizard.ps1') -Mode Export `
        -DbHost $Matches['host'] -Port $port -Database ([uri]::UnescapeDataString($Matches['db'])) -Schema $schema `
        -User ([uri]::UnescapeDataString($Matches['user'])) -Password ([uri]::UnescapeDataString($Matches['pw'])) `
        -OutDir (Join-Path $Destination 'packages')
    if ($LASTEXITCODE -ne 0) { throw 'The export failed - see the log above.' }
}

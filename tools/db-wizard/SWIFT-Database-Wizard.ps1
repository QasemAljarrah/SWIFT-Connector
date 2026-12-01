<#
  SWIFT Screening - Database Transfer Wizard
  ------------------------------------------
  Moves the SWIFT screening PostgreSQL database to another environment.

    Export  : reads the database on this machine and writes a package
              (database.dump + manifest.json with row counts and a SHA-256 checksum).
    Install : creates the application login and the database on any PostgreSQL
              server (version 12 or later), loads the package, checks every table's
              row count against the manifest and can point the SWIFT app at it.

  The PostgreSQL client tools travel in the "pgtools" folder next to this script,
  so the target machine needs nothing installed except Windows PowerShell 5.1.

  Run with no parameters for the wizard window. For scripted use:
    -Mode Export  -DbHost localhost -Port 5432 -Database swift_screening -User swift_app -Password ... [-OutDir path] [-IncludeSessions] [-SchemaOnly]
    -Mode Install -Package <folder> -DbHost host -Port 5432 -AdminUser postgres -AdminPassword ... -Database swift_screening -AppUser swift_app -AppPassword ... [-Replace] [-AppFolder path]
#>
[CmdletBinding()]
param(
    [ValidateSet('Gui', 'Export', 'Install')] [string]$Mode = 'Gui',
    [string]$DbHost = 'localhost',
    [int]$Port = 5432,
    [string]$Database = 'swift_screening',
    [string]$Schema = 'public',
    [string]$User = 'swift_app',
    [string]$Password = '',
    [string]$OutDir = '',
    [switch]$IncludeSessions,
    [switch]$SchemaOnly,
    [string]$Package = '',
    [string]$AdminUser = 'postgres',
    [string]$AdminPassword = '',
    [string]$MaintenanceDb = 'postgres',
    [string]$AppUser = 'swift_app',
    [string]$AppPassword = '',
    [switch]$Replace,
    [string]$AppFolder = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$script:Root = $PSScriptRoot
$script:WizardVersion = '1.0'
$script:SessionTables = @('app_user_sessions', 'app_login_events')
$script:LogFile = $null
$script:Gui = $false

# ============================================================================
#  Helpers
# ============================================================================
function Write-Log {
    param([string]$Text, [string]$Level = 'info')
    $stamp = Get-Date -Format 'HH:mm:ss'
    $prefix = switch ($Level) { 'ok' { '[ OK ]' } 'warn' { '[WARN]' } 'error' { '[FAIL]' } 'step' { '[....]' } default { '      ' } }
    $line = "$stamp $prefix $Text"
    if ($script:LogFile) { Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8 }
    if ($script:Gui -and $script:LogBox) {
        $script:LogBox.AppendText($line + [Environment]::NewLine)
        [System.Windows.Forms.Application]::DoEvents()
    } else {
        $color = switch ($Level) { 'ok' { 'Green' } 'warn' { 'Yellow' } 'error' { 'Red' } 'step' { 'Cyan' } default { 'Gray' } }
        Write-Host $line -ForegroundColor $color
    }
}

function Set-Progress([int]$Percent, [string]$Status) {
    if ($script:Gui -and $script:ProgressBar) {
        $script:ProgressBar.Value = [Math]::Max(0, [Math]::Min(100, $Percent))
        if ($Status) { $script:ProgressLabel.Text = $Status }
        [System.Windows.Forms.Application]::DoEvents()
    }
}

function Start-LogFile([string]$Folder, [string]$Name) {
    New-Item -ItemType Directory -Force -Path $Folder | Out-Null
    $script:LogFile = Join-Path $Folder ("{0}-{1}.log" -f $Name, (Get-Date -Format 'yyyyMMdd-HHmmss'))
    Add-Content -LiteralPath $script:LogFile -Value "SWIFT Database Wizard $script:WizardVersion - $Name - $(Get-Date -Format s) on $env:COMPUTERNAME" -Encoding UTF8
}

function Get-PgTool([string]$Name) {
    $local = Join-Path $script:Root "pgtools\$Name.exe"
    if (Test-Path -LiteralPath $local) { return $local }
    $cmd = Get-Command "$Name.exe" -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $installed = Get-ChildItem 'C:\Program Files\PostgreSQL\*\bin' -Directory -ErrorAction SilentlyContinue |
        Sort-Object { [int]($_.Parent.Name -replace '\D.*$', '0') } -Descending |
        ForEach-Object { Join-Path $_.FullName "$Name.exe" } | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if ($installed) { return $installed }
    throw "PostgreSQL tool '$Name' was not found. Keep the 'pgtools' folder next to the wizard."
}

function Quote-Arg([string]$Value) {
    if ($Value -eq '') { return '""' }
    if ($Value -notmatch '[\s"]') { return $Value }
    return '"' + ($Value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

# Runs a PostgreSQL tool with the password in PGPASSWORD (never on the command line)
# and keeps the window responsive while it works.
function Invoke-PgTool {
    param([string]$Tool, [string[]]$Arguments, [string]$Pass)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = Get-PgTool $Tool
    $psi.Arguments = ($Arguments | ForEach-Object { Quote-Arg $_ }) -join ' '
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.EnvironmentVariables['PGPASSWORD'] = $Pass
    $psi.EnvironmentVariables['PGCONNECT_TIMEOUT'] = '10'
    $psi.EnvironmentVariables['PGCLIENTENCODING'] = 'UTF8'
    $psi.EnvironmentVariables['PGAPPNAME'] = 'swift-db-wizard'
    $psi.EnvironmentVariables['PGSSLMODE'] = 'prefer'
    $process = [System.Diagnostics.Process]::Start($psi)
    $outTask = $process.StandardOutput.ReadToEndAsync()
    $errTask = $process.StandardError.ReadToEndAsync()
    while (-not $process.WaitForExit(150)) {
        if ($script:Gui) { [System.Windows.Forms.Application]::DoEvents() }
    }
    $process.WaitForExit()
    [pscustomobject]@{ Code = $process.ExitCode; Out = $outTask.Result; Err = $errTask.Result.Trim() }
}

function Get-PgError([string]$Text) {
    $lines = @($Text -split "`r?`n" | Where-Object { $_ -match '\S' })
    $important = @($lines | Where-Object { $_ -match 'FATAL|ERROR|error:|could not|failed' })
    $pick = if ($important.Count) { $important } else { $lines }
    $message = (($pick | Select-Object -First 3) -join ' ') -replace '^.*?(FATAL|ERROR):\s*', '$1: '
    if ($message -match 'password authentication failed') { return "The password is wrong for this user ($message)" }
    if ($message -match 'Connection refused|could not connect|timeout expired|could not translate host') {
        return "Cannot reach the PostgreSQL server. Check the host, the port and the firewall ($message)"
    }
    if ($message -match 'no pg_hba.conf entry') { return "The server does not allow this login from this computer: add a line to pg_hba.conf ($message)" }
    if (-not $message) { return 'The PostgreSQL tool stopped without a message.' }
    return $message
}

# Runs SQL through psql. SQL goes in a temporary file, so passwords in
# CREATE ROLE statements never appear in a process list.
function Invoke-Sql {
    param($Conn, [string]$Sql, [string]$Db = $null, [switch]$Single)
    $file = [System.IO.Path]::GetTempFileName()
    try {
        [System.IO.File]::WriteAllText($file, $Sql, (New-Object System.Text.UTF8Encoding $false))
        $target = if ($Db) { $Db } else { $Conn.Database }
        $argsList = @('-X', '-q', '-A', '-t', '-v', 'ON_ERROR_STOP=1', '-h', $Conn.Host, '-p', "$($Conn.Port)", '-U', $Conn.User, '-d', $target, '-f', $file)
        if ($Single) { $argsList = @('--single-transaction') + $argsList }
        $result = Invoke-PgTool -Tool 'psql' -Arguments $argsList -Pass $Conn.Password
        if ($result.Code -ne 0) { throw (Get-PgError $result.Err) }
        return $result.Out.Trim()
    } finally {
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
    }
}

function Sql-Literal([string]$Value) { return "'" + ($Value -replace "'", "''") + "'" }

function Assert-Identifier([string]$Value, [string]$What) {
    if ($Value -notmatch '^[a-z_][a-z0-9_]{0,62}$') {
        throw "$What '$Value' must use lower-case letters, digits and underscores only, and start with a letter."
    }
}

function New-Conn([string]$H, [int]$P, [string]$D, [string]$U, [string]$Pw) {
    [pscustomobject]@{ Host = $H.Trim(); Port = $P; Database = $D.Trim(); User = $U.Trim(); Password = $Pw }
}

function Test-PgConnection($Conn) {
    $info = Invoke-Sql $Conn "select current_setting('server_version_num') || '|' || current_setting('server_version') || '|' || (select rolsuper::text from pg_roles where rolname = current_user) || '|' || (select (rolcreaterole or rolsuper)::text from pg_roles where rolname = current_user) || '|' || (select (rolcreatedb or rolsuper)::text from pg_roles where rolname = current_user);"
    $parts = $info -split '\|'
    [pscustomobject]@{
        VersionNum = [int]$parts[0]; Version = ($parts[1] -split ' ')[0]
        Superuser = $parts[2] -eq 'true'; CreateRole = $parts[3] -eq 'true'; CreateDb = $parts[4] -eq 'true'
    }
}

function Get-Sha256([string]$Path) {
    $stream = [System.IO.File]::OpenRead($Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return (([System.BitConverter]::ToString($sha.ComputeHash($stream))) -replace '-', '').ToLower() }
    finally { $sha.Dispose(); $stream.Dispose() }
}

function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return '{0:N1} GB' -f ($Bytes / 1GB) }
    if ($Bytes -ge 1MB) { return '{0:N1} MB' -f ($Bytes / 1MB) }
    return '{0:N0} KB' -f [Math]::Ceiling($Bytes / 1KB)
}

# ---- SWIFT app configuration ------------------------------------------------
function Find-AppFolder {
    $candidates = @()
    $settingsFile = Join-Path $script:Root 'wizard-settings.json'
    if (Test-Path -LiteralPath $settingsFile) {
        try { $candidates += (Get-Content -LiteralPath $settingsFile -Raw | ConvertFrom-Json).app_folder } catch { }
    }
    $candidates += (Join-Path $script:Root '..\..')
    $candidates += (Join-Path $script:Root '..')
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath (Join-Path $candidate 'config\app_config.json'))) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    return ''
}

function Read-AppConnection([string]$Folder) {
    if (-not $Folder) { return $null }
    $file = Join-Path $Folder 'config\app_config.json'
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    try { $config = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json } catch { return $null }
    if (-not $config.PSObject.Properties['database']) { return $null }
    $url = [string]$config.database.connection_string
    if ($url -notmatch '^postgres(ql)?(\+\w+)?://(?<user>[^:@/]+)(:(?<pw>[^@/]*))?@(?<host>[^:/]+)(:(?<port>\d+))?/(?<db>[^?]+)') { return $null }
    $schemaName = 'public'
    if ($config.database.PSObject.Properties['schema'] -and $config.database.schema) { $schemaName = [string]$config.database.schema }
    [pscustomobject]@{
        Host = $Matches['host']; Port = $(if ($Matches['port']) { [int]$Matches['port'] } else { 5432 })
        Database = [uri]::UnescapeDataString($Matches['db']); User = [uri]::UnescapeDataString($Matches['user'])
        Password = $(if ($Matches['pw']) { [uri]::UnescapeDataString($Matches['pw']) } else { '' }); Schema = $schemaName
    }
}

function Update-AppConfig([string]$Folder, $Conn, [string]$SchemaName) {
    $file = Join-Path $Folder 'config\app_config.json'
    if (-not (Test-Path -LiteralPath $file)) { throw "No config\app_config.json in $Folder" }
    $backup = "$file.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    Copy-Item -LiteralPath $file -Destination $backup
    $config = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
    $url = 'postgresql+psycopg://{0}:{1}@{2}:{3}/{4}' -f [uri]::EscapeDataString($Conn.User), [uri]::EscapeDataString($Conn.Password), $Conn.Host, $Conn.Port, $Conn.Database
    $database = [pscustomobject]@{ connection_string = $url; schema = $SchemaName }
    if ($config.PSObject.Properties['database']) {
        $config.database | Add-Member -NotePropertyName connection_string -NotePropertyValue $url -Force
        $config.database | Add-Member -NotePropertyName schema -NotePropertyValue $SchemaName -Force
    } else {
        $config | Add-Member -NotePropertyName database -NotePropertyValue $database
    }
    $json = $config | ConvertTo-Json -Depth 50
    [System.IO.File]::WriteAllText($file, $json, (New-Object System.Text.UTF8Encoding $false))
    return $backup
}

# ============================================================================
#  Export
# ============================================================================
function Get-TableCounts($Conn, [string]$SchemaName) {
    $build = "select coalesce(string_agg(format('select %L || ''|'' || count(*) from %I.%I', table_name, table_schema, table_name), ' union all ' order by table_name), '') from information_schema.tables where table_schema = $(Sql-Literal $SchemaName) and table_type = 'BASE TABLE';"
    $countSql = Invoke-Sql $Conn $build
    $counts = [ordered]@{}
    if (-not $countSql) { return $counts }
    foreach ($line in ((Invoke-Sql $Conn ($countSql + ';')) -split "`r?`n")) {
        if ($line -match '^(.+)\|(\d+)$') { $counts[$Matches[1]] = [long]$Matches[2] }
    }
    return $counts
}

function Invoke-Export {
    param($Conn, [string]$SchemaName, [string]$Destination, [bool]$KeepSessions, [bool]$NoData)
    Set-Progress 5 'Connecting to the database...'
    Write-Log "Connecting to $($Conn.Host):$($Conn.Port)/$($Conn.Database) as $($Conn.User)" 'step'
    $server = Test-PgConnection $Conn
    Write-Log "Connected - PostgreSQL $($server.Version)" 'ok'

    Set-Progress 15 'Counting rows in every table...'
    $counts = Get-TableCounts $Conn $SchemaName
    if ($counts.Count -eq 0) { throw "Schema '$SchemaName' has no tables." }
    $total = 0; foreach ($value in $counts.Values) { $total += $value }
    Write-Log ("{0} tables, {1:N0} rows" -f $counts.Count, $total) 'ok'

    $stamp = Get-Date -Format 'yyyy-MM-dd_HHmm'
    $folder = Join-Path $Destination ("{0}_{1}" -f $Conn.Database, $stamp)
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $dumpFile = Join-Path $folder 'database.dump'
    try {

    $dumpArgs = @('-h', $Conn.Host, '-p', "$($Conn.Port)", '-U', $Conn.User, '-d', $Conn.Database, '-n', $SchemaName,
                  '-Fc', '-Z', '6', '--no-owner', '--no-privileges', '-f', $dumpFile)
    $leftOut = @()
    if ($NoData) { $dumpArgs += '--schema-only'; $leftOut = @($counts.Keys) }
    elseif (-not $KeepSessions) {
        foreach ($table in $script:SessionTables) {
            if ($counts.Contains($table)) { $dumpArgs += "--exclude-table-data=$SchemaName.$table"; $leftOut += $table }
        }
    }
    if ($leftOut.Count -and -not $NoData) { Write-Log ("Leaving out the rows of: " + ($leftOut -join ', ')) }

    Set-Progress 30 'Exporting (pg_dump)...'
    Write-Log 'Exporting the database (pg_dump)' 'step'
    $result = Invoke-PgTool -Tool 'pg_dump' -Arguments $dumpArgs -Pass $Conn.Password
    if ($result.Code -ne 0) { throw ("pg_dump failed: " + (Get-PgError $result.Err)) }
    $size = (Get-Item -LiteralPath $dumpFile).Length
    Write-Log ("Export written - {0}" -f (Format-Size $size)) 'ok'

    Set-Progress 80 'Calculating checksum...'
    $hash = Get-Sha256 $dumpFile
    $tables = [ordered]@{}
    foreach ($name in $counts.Keys) {
        $expected = $counts[$name]
        if ($leftOut -contains $name) { $expected = 0 }
        $tables[$name] = [ordered]@{ rows = $expected; source_rows = $counts[$name]; data_included = -not ($leftOut -contains $name) }
    }
    $manifest = [ordered]@{
        format = 'swift-db-package'; format_version = 1; wizard_version = $script:WizardVersion
        created_at = (Get-Date).ToString('s'); created_on = $env:COMPUTERNAME; created_by = $env:USERNAME
        source = [ordered]@{ host = $Conn.Host; port = $Conn.Port; database = $Conn.Database; schema = $SchemaName; user = $Conn.User;
                             server_version = $server.Version; server_version_num = $server.VersionNum }
        options = [ordered]@{ schema_only = $NoData; sessions_included = ($KeepSessions -and -not $NoData) }
        dump = [ordered]@{ file = 'database.dump'; bytes = $size; sha256 = $hash; tool_version = (& (Get-PgTool 'pg_dump') --version) }
        totals = [ordered]@{ tables = $counts.Count; rows = $total }
        tables = $tables
    }
    $manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $folder 'manifest.json') -Encoding UTF8
    Write-Log "Package ready: $folder" 'ok'
    } catch {
        Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
        throw
    }
    Set-Progress 100 'Export finished'
    return $folder
}

# ============================================================================
#  Install
# ============================================================================
function Read-Package([string]$Folder) {
    $manifestFile = Join-Path $Folder 'manifest.json'
    if (-not (Test-Path -LiteralPath $manifestFile)) { throw "No manifest.json in $Folder. Choose a folder made by the Export step." }
    $manifest = Get-Content -LiteralPath $manifestFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.format -ne 'swift-db-package') { throw 'This folder is not a SWIFT database package.' }
    $dump = Join-Path $Folder $manifest.dump.file
    if (-not (Test-Path -LiteralPath $dump)) { throw "The package is missing $($manifest.dump.file)." }
    [pscustomobject]@{ Folder = (Resolve-Path -LiteralPath $Folder).Path; Manifest = $manifest; Dump = $dump }
}

function Get-Packages {
    $roots = @((Join-Path $script:Root 'packages'), $script:Root)
    $found = @()
    foreach ($rootFolder in $roots) {
        if (-not (Test-Path -LiteralPath $rootFolder)) { continue }
        foreach ($manifest in Get-ChildItem -LiteralPath $rootFolder -Filter manifest.json -Recurse -Depth 2 -ErrorAction SilentlyContinue) {
            try { $found += Read-Package $manifest.DirectoryName } catch { }
        }
    }
    return @($found | Sort-Object { $_.Manifest.created_at } -Descending | Group-Object Folder | ForEach-Object { $_.Group[0] })
}

function Describe-Package($Pkg) {
    $m = $Pkg.Manifest
    $lines = @(
        "Database : $($m.source.database)  (schema $($m.source.schema))",
        "From     : $($m.source.host):$($m.source.port), PostgreSQL $($m.source.server_version)",
        "Created  : $($m.created_at -replace 'T', ' ') on $($m.created_on)",
        ("Contents : {0} tables, {1:N0} rows, {2}" -f $m.totals.tables, [long]$m.totals.rows, (Format-Size ([long]$m.dump.bytes)))
    )
    if ($m.options.schema_only) { $lines += 'Note     : structure only - no data rows' }
    elseif (-not $m.options.sessions_included) { $lines += 'Note     : sign-in sessions and login history are not included' }
    return ($lines -join [Environment]::NewLine)
}

function Invoke-Install {
    param($Pkg, $Admin, [string]$MaintDb, [string]$DbName, [string]$RoleName, [string]$RolePassword,
          [bool]$ReplaceExisting, [string]$ConfigFolder)
    $manifest = $Pkg.Manifest
    $schemaName = [string]$manifest.source.schema
    Assert-Identifier $DbName 'Database name'
    Assert-Identifier $RoleName 'Application user'
    if ($RolePassword.Length -lt 8) { throw 'The application password must have at least 8 characters.' }

    Set-Progress 3 'Checking the package...'
    Write-Log "Checking package $($Pkg.Folder)" 'step'
    $hash = Get-Sha256 $Pkg.Dump
    if ($hash -ne $manifest.dump.sha256) { throw 'The package is damaged: database.dump does not match its checksum. Copy it again.' }
    Write-Log 'Package checksum is correct' 'ok'

    Set-Progress 8 'Connecting to the target server...'
    $adminConn = New-Conn $Admin.Host $Admin.Port $MaintDb $Admin.User $Admin.Password
    Write-Log "Connecting to $($adminConn.Host):$($adminConn.Port) as $($adminConn.User)" 'step'
    $server = Test-PgConnection $adminConn
    Write-Log "Connected - PostgreSQL $($server.Version)$(if ($server.Superuser) { ' (superuser)' })" 'ok'
    if ($server.VersionNum -lt 120000) { throw "PostgreSQL $($server.Version) is too old. Version 12 or later is required." }
    if (-not $server.CreateRole) { throw "User '$($adminConn.User)' cannot create logins (needs CREATEROLE or superuser)." }
    if (-not $server.CreateDb) { throw "User '$($adminConn.User)' cannot create databases (needs CREATEDB or superuser)." }
    if ($server.VersionNum -lt [int]$manifest.source.server_version_num) {
        Write-Log "The target server is older than the source ($($manifest.source.server_version)); newer-only settings are removed while loading." 'warn'
    }

    # --- application login ----------------------------------------------------
    Set-Progress 15 'Creating the application login...'
    $roleLit = Sql-Literal $RoleName
    $exists = Invoke-Sql $adminConn "select count(*) from pg_roles where rolname = $roleLit;"
    if ($exists -eq '1') {
        Invoke-Sql $adminConn "alter role `"$RoleName`" with login password $(Sql-Literal $RolePassword);" | Out-Null
        Write-Log "Login '$RoleName' already exists - password updated" 'ok'
    } else {
        Invoke-Sql $adminConn "create role `"$RoleName`" with login password $(Sql-Literal $RolePassword);" | Out-Null
        Write-Log "Login '$RoleName' created" 'ok'
    }
    if (-not $server.Superuser) {
        try { Invoke-Sql $adminConn "grant `"$RoleName`" to current_user;" | Out-Null } catch { Write-Log "Could not grant '$RoleName' to $($adminConn.User): $($_.Exception.Message)" 'warn' }
    }

    # --- database ---------------------------------------------------------------
    Set-Progress 22 'Creating the database...'
    $dbLit = Sql-Literal $DbName
    $dbExists = Invoke-Sql $adminConn "select count(*) from pg_database where datname = $dbLit;"
    if ($dbExists -eq '1') {
        if (-not $ReplaceExisting) {
            throw "Database '$DbName' already exists on this server. Choose another name, or choose 'Replace it' to delete it and load the package."
        }
        Write-Log "Deleting the existing database '$DbName'" 'warn'
        Invoke-Sql $adminConn "select pg_terminate_backend(pid) from pg_stat_activity where datname = $dbLit and pid <> pg_backend_pid();" | Out-Null
        Invoke-Sql $adminConn "drop database `"$DbName`";" | Out-Null
    }
    Invoke-Sql $adminConn "create database `"$DbName`" with owner `"$RoleName`" encoding 'UTF8' template template0;" | Out-Null
    Write-Log "Database '$DbName' created (owner $RoleName, UTF8)" 'ok'
    Invoke-Sql $adminConn "revoke all on database `"$DbName`" from public; grant connect, temporary on database `"$DbName`" to `"$RoleName`";" | Out-Null

    $appConn = New-Conn $Admin.Host $Admin.Port $DbName $RoleName $RolePassword
    try {
    if ($schemaName -ne 'public') {
        Invoke-Sql $appConn "create schema if not exists `"$schemaName`";" | Out-Null
    }

    # --- load -------------------------------------------------------------------
    Set-Progress 30 'Preparing the data...'
    Write-Log 'Preparing the SQL script from the package' 'step'
    $work = Join-Path ([System.IO.Path]::GetTempPath()) ("swift-db-wizard-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $sqlFile = Join-Path $work 'restore.sql'
    try {
        $result = Invoke-PgTool -Tool 'pg_restore' -Arguments @('--no-owner', '--no-privileges', '-f', $sqlFile, $Pkg.Dump) -Pass ''
        if ($result.Code -ne 0) { throw ("pg_restore could not read the package: " + (Get-PgError $result.Err)) }
        # Make the script fit the new database: the schema may already exist (public always
        # does) and pg_dump 17 writes "SET transaction_timeout", which older servers reject.
        $filtered = Join-Path $work 'restore-compatible.sql'
        $reader = New-Object System.IO.StreamReader($sqlFile, [System.Text.Encoding]::UTF8)
        $writer = New-Object System.IO.StreamWriter($filtered, $false, (New-Object System.Text.UTF8Encoding $false))
        $oldServer = $server.VersionNum -lt 170000
        try {
            while ($null -ne ($line = $reader.ReadLine())) {
                if ($oldServer -and $line -match '^SET transaction_timeout\b') { continue }
                if ($line -match '^CREATE SCHEMA (\S+);$') { $line = "CREATE SCHEMA IF NOT EXISTS $($Matches[1]);" }
                if ($line -match '^COMMENT ON SCHEMA ') { continue }
                $writer.WriteLine($line)
            }
        } finally { $reader.Close(); $writer.Close() }
        $sqlFile = $filtered

        Set-Progress 40 'Loading tables and data (this can take a few minutes)...'
        Write-Log "Loading into $DbName as $RoleName (one transaction: all or nothing)" 'step'
        $loadArgs = @('-X', '-q', '--single-transaction', '-v', 'ON_ERROR_STOP=1', '-h', $appConn.Host, '-p', "$($appConn.Port)",
                      '-U', $appConn.User, '-d', $appConn.Database, '-f', $sqlFile)
        $result = Invoke-PgTool -Tool 'psql' -Arguments $loadArgs -Pass $appConn.Password
        if ($result.Code -ne 0) {
            throw ("Loading failed and nothing was kept: " + (Get-PgError $result.Err))
        }
        Write-Log 'Tables, data, functions, triggers and views loaded' 'ok'
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }

    Set-Progress 80 'Checking every table...'
    Write-Log 'Comparing row counts with the package' 'step'
    Invoke-Sql $appConn 'analyze;' | Out-Null
    $actual = Get-TableCounts $appConn $schemaName
    $problems = @()
    foreach ($property in $manifest.tables.PSObject.Properties) {
        $expected = [long]$property.Value.rows
        $name = $property.Name
        if (-not $actual.Contains($name)) { $problems += "$name is missing"; continue }
        if ($actual[$name] -ne $expected) { $problems += ("{0}: {1:N0} rows, expected {2:N0}" -f $name, $actual[$name], $expected) }
    }
    if ($problems.Count) {
        foreach ($problem in $problems) { Write-Log $problem 'error' }
        throw "The check found $($problems.Count) table(s) that do not match the package."
    }
    $loadedRows = 0; foreach ($value in $actual.Values) { $loadedRows += $value }
    Write-Log ("All {0} tables match ({1:N0} rows)" -f $actual.Count, $loadedRows) 'ok'
    } catch {
        $reason = $_.Exception.Message
        try {
            Invoke-Sql $adminConn "select pg_terminate_backend(pid) from pg_stat_activity where datname = $dbLit and pid <> pg_backend_pid();" | Out-Null
            Invoke-Sql $adminConn "drop database if exists `"$DbName`";" | Out-Null
            Write-Log "The unfinished database '$DbName' was removed, so you can simply try again." 'warn'
        } catch { Write-Log "Could not remove the unfinished database '$DbName': $($_.Exception.Message)" 'warn' }
        throw $reason
    }

    $backup = $null
    if ($ConfigFolder) {
        Set-Progress 92 'Updating the SWIFT app configuration...'
        $backup = Update-AppConfig $ConfigFolder $appConn $schemaName
        Write-Log "SWIFT app now uses $($appConn.Host):$($appConn.Port)/$DbName (old settings saved as $(Split-Path $backup -Leaf))" 'ok'
        Write-Log 'Restart the SWIFT app so it connects to the new database.' 'warn'
    }
    Set-Progress 100 'Installation finished'
    $connection = 'postgresql+psycopg://{0}:<password>@{1}:{2}/{3}' -f $RoleName, $appConn.Host, $appConn.Port, $DbName
    Write-Log "Connection string for the app: $connection" 'ok'
    return [pscustomobject]@{ Tables = $actual.Count; Rows = $loadedRows; Connection = $connection; ConfigBackup = $backup }
}

# ============================================================================
#  Command-line mode
# ============================================================================
if ($Mode -ne 'Gui') {
    try {
        if ($Mode -eq 'Export') {
            $target = if ($OutDir) { $OutDir } else { Join-Path $script:Root 'packages' }
            Start-LogFile (Join-Path $script:Root 'logs') 'export'
            $folder = Invoke-Export (New-Conn $DbHost $Port $Database $User $Password) $Schema $target $IncludeSessions.IsPresent $SchemaOnly.IsPresent
            Write-Output $folder
        } else {
            if (-not $Package) { throw '-Package is required for -Mode Install.' }
            Start-LogFile (Join-Path $script:Root 'logs') 'install'
            $pkg = Read-Package $Package
            $admin = New-Conn $DbHost $Port $MaintenanceDb $AdminUser $AdminPassword
            Invoke-Install $pkg $admin $MaintenanceDb $Database $AppUser $AppPassword $Replace.IsPresent $AppFolder | Format-List
        }
        exit 0
    } catch {
        Write-Log $_.Exception.Message 'error'
        exit 1
    }
}

# ============================================================================
#  Wizard window
# ============================================================================
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$script:Gui = $true
# The launcher hides the console, so show any unexpected error in a message box.
trap {
    [System.Windows.Forms.MessageBox]::Show("The wizard stopped unexpectedly:`n`n$($_.Exception.Message)", 'SWIFT Database Wizard', 'OK', 'Error') | Out-Null
    exit 1
}

$fontUi = New-Object System.Drawing.Font('Segoe UI', 9.5)
$fontTitle = New-Object System.Drawing.Font('Segoe UI Semibold', 14)
$fontSub = New-Object System.Drawing.Font('Segoe UI', 9.5)
$fontMono = New-Object System.Drawing.Font('Consolas', 9)
$accent = [System.Drawing.Color]::FromArgb(20, 83, 140)
$muted = [System.Drawing.Color]::FromArgb(95, 99, 104)

$form = New-Object System.Windows.Forms.Form
$form.Text = 'SWIFT Database Transfer Wizard'
$form.ClientSize = New-Object System.Drawing.Size(720, 520)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.Font = $fontUi
$form.BackColor = [System.Drawing.Color]::White

$header = New-Object System.Windows.Forms.Panel
$header.Dock = 'Top'; $header.Height = 72; $header.BackColor = $accent
$form.Controls.Add($header)
$titleLabel = New-Object System.Windows.Forms.Label
$titleLabel.ForeColor = [System.Drawing.Color]::White; $titleLabel.Font = $fontTitle
$titleLabel.Location = New-Object System.Drawing.Point(22, 10); $titleLabel.AutoSize = $true
$header.Controls.Add($titleLabel)
$subLabel = New-Object System.Windows.Forms.Label
$subLabel.ForeColor = [System.Drawing.Color]::FromArgb(210, 225, 240); $subLabel.Font = $fontSub
$subLabel.Location = New-Object System.Drawing.Point(24, 42); $subLabel.Size = New-Object System.Drawing.Size(680, 22)
$header.Controls.Add($subLabel)

$footer = New-Object System.Windows.Forms.Panel
$footer.Dock = 'Bottom'; $footer.Height = 56; $footer.BackColor = [System.Drawing.Color]::FromArgb(243, 245, 247)
$form.Controls.Add($footer)
function New-Button([string]$Text, [int]$X, [int]$Width = 96) {
    $button = New-Object System.Windows.Forms.Button
    $button.Text = $Text; $button.Size = New-Object System.Drawing.Size($Width, 32)
    $button.Location = New-Object System.Drawing.Point($X, 12)
    $footer.Controls.Add($button)
    return $button
}
$btnBack = New-Button '< Back' 390
$btnNext = New-Button 'Next >' 494
$btnCancel = New-Button 'Close' 606 92
$form.AcceptButton = $btnNext

$body = New-Object System.Windows.Forms.Panel
$body.Location = New-Object System.Drawing.Point(0, 72); $body.Size = New-Object System.Drawing.Size(720, 392)
$form.Controls.Add($body)

$script:Pages = @{}
function New-Page([string]$Name) {
    $panel = New-Object System.Windows.Forms.Panel
    $panel.Dock = 'Fill'; $panel.Visible = $false; $panel.Padding = New-Object System.Windows.Forms.Padding(24)
    $body.Controls.Add($panel)
    $script:Pages[$Name] = $panel
    return $panel
}
function Add-Label($Page, [string]$Text, [int]$X, [int]$Y, [int]$W = 640, [int]$H = 20, $Color = $null, $Font = $null) {
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $Text; $label.Location = New-Object System.Drawing.Point($X, $Y); $label.Size = New-Object System.Drawing.Size($W, $H)
    if ($Color) { $label.ForeColor = $Color }
    if ($Font) { $label.Font = $Font }
    $Page.Controls.Add($label)
    return $label
}
function Add-Field($Page, [string]$Label, [int]$Y, [string]$Value = '', [switch]$Secret, [int]$Width = 300) {
    Add-Label $Page $Label 28 ($Y + 4) 170 | Out-Null
    $box = New-Object System.Windows.Forms.TextBox
    $box.Location = New-Object System.Drawing.Point(200, $Y); $box.Size = New-Object System.Drawing.Size($Width, 24)
    $box.Text = $Value
    if ($Secret) { $box.UseSystemPasswordChar = $true }
    $Page.Controls.Add($box)
    return $box
}
function Add-Check($Page, [string]$Text, [int]$Y, [bool]$Checked, [int]$X = 28, [int]$W = 640) {
    $check = New-Object System.Windows.Forms.CheckBox
    $check.Text = $Text; $check.Checked = $Checked
    $check.Location = New-Object System.Drawing.Point($X, $Y); $check.Size = New-Object System.Drawing.Size($W, 24)
    $Page.Controls.Add($check)
    return $check
}
function Add-Status($Page, [int]$Y) { return (Add-Label $Page '' 28 $Y 650 40 $muted) }
function Set-Status($Label, [string]$Text, [string]$Kind = 'info') {
    $Label.Text = $Text
    $Label.ForeColor = switch ($Kind) {
        'ok' { [System.Drawing.Color]::FromArgb(22, 120, 60) }
        'error' { [System.Drawing.Color]::FromArgb(180, 35, 24) }
        'busy' { $accent }
        default { $muted }
    }
    [System.Windows.Forms.Application]::DoEvents()
}
function Show-Error([string]$Text) { [System.Windows.Forms.MessageBox]::Show($form, $Text, 'SWIFT Database Wizard', 'OK', 'Error') | Out-Null }

$appFolderGuess = Find-AppFolder
$appConn = Read-AppConnection $appFolderGuess

# ---- Page: welcome -----------------------------------------------------------
$pWelcome = New-Page 'welcome'
Add-Label $pWelcome 'What do you want to do?' 28 18 640 24 $null (New-Object System.Drawing.Font('Segoe UI Semibold', 11)) | Out-Null
$rbExport = New-Object System.Windows.Forms.RadioButton
$rbExport.Text = 'Export the database from this computer'; $rbExport.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 10)
$rbExport.Location = New-Object System.Drawing.Point(40, 60); $rbExport.Size = New-Object System.Drawing.Size(600, 26)
$pWelcome.Controls.Add($rbExport)
Add-Label $pWelcome 'Creates a package (database file + checksum + row counts) that you can copy to another server.' 62 88 600 20 $muted | Out-Null
$rbInstall = New-Object System.Windows.Forms.RadioButton
$rbInstall.Text = 'Install a package on a PostgreSQL server'; $rbInstall.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 10)
$rbInstall.Location = New-Object System.Drawing.Point(40, 130); $rbInstall.Size = New-Object System.Drawing.Size(600, 26)
$pWelcome.Controls.Add($rbInstall)
Add-Label $pWelcome 'Creates the login and the database, loads all tables and data, checks every table and can point the SWIFT app at it.' 62 158 620 36 $muted | Out-Null
$packagesFound = @(Get-Packages)
if ($packagesFound.Count -gt 0 -and -not $appConn) { $rbInstall.Checked = $true } else { $rbExport.Checked = $true }
$welcomeNote = if ($packagesFound.Count) { "$($packagesFound.Count) package(s) found in the 'packages' folder next to this wizard." } else { 'No package found yet next to this wizard - start with Export on the source computer.' }
Add-Label $pWelcome $welcomeNote 28 230 650 20 $muted | Out-Null
Add-Label $pWelcome 'Works with PostgreSQL 12 or later. The PostgreSQL client tools are included; nothing else needs to be installed.' 28 256 650 36 $muted | Out-Null

# ---- Page: export source -------------------------------------------------------
$pExpSource = New-Page 'exp-source'
Add-Label $pExpSource 'The database to export. These values were read from the SWIFT app configuration when it was found.' 28 8 650 20 $muted | Out-Null
$eHost = Add-Field $pExpSource 'Server' 44 $(if ($appConn) { $appConn.Host } else { 'localhost' })
$ePort = Add-Field $pExpSource 'Port' 78 $(if ($appConn) { "$($appConn.Port)" } else { '5432' }) -Width 90
$eDb = Add-Field $pExpSource 'Database' 112 $(if ($appConn) { $appConn.Database } else { 'swift_screening' })
$eSchema = Add-Field $pExpSource 'Schema' 146 $(if ($appConn) { $appConn.Schema } else { 'public' })
$eUser = Add-Field $pExpSource 'User' 180 $(if ($appConn) { $appConn.User } else { 'swift_app' })
$ePass = Add-Field $pExpSource 'Password' 214 $(if ($appConn) { $appConn.Password } else { '' }) -Secret
$eTest = New-Object System.Windows.Forms.Button
$eTest.Text = 'Test connection'; $eTest.Location = New-Object System.Drawing.Point(200, 252); $eTest.Size = New-Object System.Drawing.Size(140, 30)
$pExpSource.Controls.Add($eTest)
$eStatus = Add-Status $pExpSource 296

# ---- Page: export options --------------------------------------------------------
$pExpOptions = New-Page 'exp-options'
Add-Label $pExpOptions 'What goes into the package' 28 8 640 22 $null (New-Object System.Drawing.Font('Segoe UI Semibold', 10)) | Out-Null
$eData = Add-Check $pExpOptions 'Tables and all data (messages, results, BIC directory, risk countries, users, settings)' 40 $true
$eSessions = Add-Check $pExpOptions 'Leave out sign-in sessions and login history (recommended for a new environment)' 70 $true
Add-Label $pExpOptions 'Unticking the first option exports the structure only: empty tables, functions, triggers and views.' 50 98 620 20 $muted | Out-Null
Add-Label $pExpOptions 'Save the package in' 28 140 640 20 | Out-Null
$eOut = New-Object System.Windows.Forms.TextBox
$eOut.Location = New-Object System.Drawing.Point(28, 164); $eOut.Size = New-Object System.Drawing.Size(540, 24)
$eOut.Text = Join-Path $script:Root 'packages'
$pExpOptions.Controls.Add($eOut)
$eBrowse = New-Object System.Windows.Forms.Button
$eBrowse.Text = 'Browse...'; $eBrowse.Location = New-Object System.Drawing.Point(576, 162); $eBrowse.Size = New-Object System.Drawing.Size(100, 28)
$pExpOptions.Controls.Add($eBrowse)
Add-Label $pExpOptions "Tip: keep the default folder. Copy this whole wizard folder to the other computer and it finds the package by itself." 28 204 650 36 $muted | Out-Null
Add-Label $pExpOptions 'The package contains your data. Store and copy it as carefully as the database itself.' 28 246 650 20 ([System.Drawing.Color]::FromArgb(150, 90, 0)) | Out-Null

# ---- Page: install package ----------------------------------------------------------
$pInsPkg = New-Page 'ins-package'
Add-Label $pInsPkg 'Choose the package to install' 28 8 640 22 $null (New-Object System.Drawing.Font('Segoe UI Semibold', 10)) | Out-Null
$iPkgList = New-Object System.Windows.Forms.ComboBox
$iPkgList.DropDownStyle = 'DropDownList'; $iPkgList.Location = New-Object System.Drawing.Point(28, 38); $iPkgList.Size = New-Object System.Drawing.Size(540, 26)
$pInsPkg.Controls.Add($iPkgList)
$iBrowse = New-Object System.Windows.Forms.Button
$iBrowse.Text = 'Browse...'; $iBrowse.Location = New-Object System.Drawing.Point(576, 36); $iBrowse.Size = New-Object System.Drawing.Size(100, 28)
$pInsPkg.Controls.Add($iBrowse)
$iPkgInfo = New-Object System.Windows.Forms.TextBox
$iPkgInfo.Multiline = $true; $iPkgInfo.ReadOnly = $true; $iPkgInfo.Font = $fontMono; $iPkgInfo.BackColor = [System.Drawing.Color]::FromArgb(248, 249, 250)
$iPkgInfo.Location = New-Object System.Drawing.Point(28, 80); $iPkgInfo.Size = New-Object System.Drawing.Size(648, 110)
$pInsPkg.Controls.Add($iPkgInfo)
$script:SelectedPackage = $null
$script:PackageItems = New-Object System.Collections.ArrayList
function Add-PackageItem($Pkg) {
    foreach ($existing in $script:PackageItems) { if ($existing.Folder -eq $Pkg.Folder) { return [array]::IndexOf($script:PackageItems.ToArray(), $existing) } }
    [void]$script:PackageItems.Add($Pkg)
    $label = "{0}  -  {1}  ({2:N0} rows)" -f $Pkg.Manifest.source.database, ($Pkg.Manifest.created_at -replace 'T', ' '), [long]$Pkg.Manifest.totals.rows
    return $iPkgList.Items.Add($label)
}
foreach ($pkg in $packagesFound) { Add-PackageItem $pkg | Out-Null }
$iPkgList.Add_SelectedIndexChanged({
    if ($iPkgList.SelectedIndex -ge 0) {
        $script:SelectedPackage = $script:PackageItems[$iPkgList.SelectedIndex]
        $iPkgInfo.Text = (Describe-Package $script:SelectedPackage) + [Environment]::NewLine + "Folder   : $($script:SelectedPackage.Folder)"
    }
})
if ($iPkgList.Items.Count) { $iPkgList.SelectedIndex = 0 }
$iBrowse.Add_Click({
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Title = 'Choose manifest.json in the package folder'; $dialog.Filter = 'Package manifest (manifest.json)|manifest.json'
    if ($dialog.ShowDialog($form) -eq 'OK') {
        try { $iPkgList.SelectedIndex = Add-PackageItem (Read-Package (Split-Path $dialog.FileName -Parent)) }
        catch { Show-Error $_.Exception.Message }
    }
})

# ---- Page: install target ------------------------------------------------------------
$pInsTarget = New-Page 'ins-target'
Add-Label $pInsTarget 'The PostgreSQL server that receives the database. Sign in with an administrator (for example postgres).' 28 8 650 20 $muted | Out-Null
$tHost = Add-Field $pInsTarget 'Server' 44 'localhost'
$tPort = Add-Field $pInsTarget 'Port' 78 '5432' -Width 90
$tAdmin = Add-Field $pInsTarget 'Administrator user' 112 'postgres'
$tAdminPass = Add-Field $pInsTarget 'Administrator password' 146 '' -Secret
$tMaint = Add-Field $pInsTarget 'Maintenance database' 180 'postgres'
$tTest = New-Object System.Windows.Forms.Button
$tTest.Text = 'Test connection'; $tTest.Location = New-Object System.Drawing.Point(200, 218); $tTest.Size = New-Object System.Drawing.Size(140, 30)
$pInsTarget.Controls.Add($tTest)
$tStatus = Add-Status $pInsTarget 262
Add-Label $pInsTarget 'The administrator password is used only during the installation and is not saved.' 28 312 650 20 $muted | Out-Null

# ---- Page: install database -----------------------------------------------------------
$pInsDb = New-Page 'ins-database'
Add-Label $pInsDb 'The new database and the login the SWIFT app will use' 28 8 650 22 $null (New-Object System.Drawing.Font('Segoe UI Semibold', 10)) | Out-Null
$dName = Add-Field $pInsDb 'Database name' 40 'swift_screening'
$dUser = Add-Field $pInsDb 'Application user' 74 'swift_app'
$dPass = Add-Field $pInsDb 'Application password' 108 '' -Secret
$dPass2 = Add-Field $pInsDb 'Confirm password' 142 '' -Secret
$dReplace = Add-Check $pInsDb 'If the database already exists, delete it and replace it with the package' 180 $false
$dConfig = Add-Check $pInsDb 'Point the SWIFT app in this folder at the new database:' 214 $false
$dFolder = New-Object System.Windows.Forms.TextBox
$dFolder.Location = New-Object System.Drawing.Point(48, 242); $dFolder.Size = New-Object System.Drawing.Size(520, 24); $dFolder.Text = $appFolderGuess
$pInsDb.Controls.Add($dFolder)
$dBrowse = New-Object System.Windows.Forms.Button
$dBrowse.Text = 'Browse...'; $dBrowse.Location = New-Object System.Drawing.Point(576, 240); $dBrowse.Size = New-Object System.Drawing.Size(100, 28)
$pInsDb.Controls.Add($dBrowse)
Add-Label $pInsDb 'The app folder is the one that contains run-app.bat and the config folder. Its current settings are backed up first.' 48 274 630 36 $muted | Out-Null
$dBrowse.Add_Click({
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = 'Choose the SWIFT app folder (it contains the config folder)'
    if ($dialog.ShowDialog($form) -eq 'OK') { $dFolder.Text = $dialog.SelectedPath; $dConfig.Checked = $true }
})

# ---- Page: run (shared by export and install) -------------------------------------------
$pRun = New-Page 'run'
$script:ProgressLabel = Add-Label $pRun 'Ready' 28 6 650 20
$script:ProgressLabel.AutoEllipsis = $true
$script:ProgressBar = New-Object System.Windows.Forms.ProgressBar
$script:ProgressBar.Location = New-Object System.Drawing.Point(28, 30); $script:ProgressBar.Size = New-Object System.Drawing.Size(648, 18)
$pRun.Controls.Add($script:ProgressBar)
$script:LogBox = New-Object System.Windows.Forms.TextBox
$script:LogBox.Multiline = $true; $script:LogBox.ReadOnly = $true; $script:LogBox.ScrollBars = 'Vertical'; $script:LogBox.Font = $fontMono
$script:LogBox.BackColor = [System.Drawing.Color]::FromArgb(248, 249, 250)
$script:LogBox.Location = New-Object System.Drawing.Point(28, 60); $script:LogBox.Size = New-Object System.Drawing.Size(648, 270)
$pRun.Controls.Add($script:LogBox)
$rOpen = New-Object System.Windows.Forms.Button
$rOpen.Text = 'Open folder'; $rOpen.Location = New-Object System.Drawing.Point(28, 340); $rOpen.Size = New-Object System.Drawing.Size(120, 30); $rOpen.Visible = $false
$pRun.Controls.Add($rOpen)
$rLog = New-Object System.Windows.Forms.Button
$rLog.Text = 'Open log file'; $rLog.Location = New-Object System.Drawing.Point(156, 340); $rLog.Size = New-Object System.Drawing.Size(120, 30); $rLog.Visible = $false
$pRun.Controls.Add($rLog)
$script:OpenTarget = $null
$rOpen.Add_Click({ if ($script:OpenTarget) { Start-Process explorer.exe $script:OpenTarget } })
$rLog.Add_Click({ if ($script:LogFile) { Start-Process notepad.exe $script:LogFile } })

# ---- Navigation -----------------------------------------------------------------------
$flows = @{
    export  = @('welcome', 'exp-source', 'exp-options', 'run')
    install = @('welcome', 'ins-package', 'ins-target', 'ins-database', 'run')
}
$titles = @{
    'welcome'      = @('Database Transfer Wizard', 'Move the SWIFT screening database to another environment.')
    'exp-source'   = @('Export - source database', 'Step 1 of 3: connect to the database on this computer.')
    'exp-options'  = @('Export - package options', 'Step 2 of 3: choose what to include and where to save it.')
    'ins-package'  = @('Install - package', 'Step 1 of 4: choose the exported package.')
    'ins-target'   = @('Install - target server', 'Step 2 of 4: connect to the PostgreSQL server.')
    'ins-database' = @('Install - database and login', 'Step 3 of 4: name the database and the application login.')
}
$script:Flow = 'export'
$script:Index = 0
$script:Running = $false
$script:Finished = $false

function Show-Page {
    $name = $flows[$script:Flow][$script:Index]
    foreach ($page in $script:Pages.Values) { $page.Visible = $false }
    $script:Pages[$name].Visible = $true
    if ($name -eq 'run') {
        if ($script:Flow -eq 'export') { $titleLabel.Text = 'Export - running'; $subLabel.Text = 'Step 3 of 3: creating the package.' }
        else { $titleLabel.Text = 'Install - running'; $subLabel.Text = 'Step 4 of 4: creating and loading the database.' }
    } else {
        $titleLabel.Text = $titles[$name][0]; $subLabel.Text = $titles[$name][1]
    }
    $btnBack.Enabled = ($script:Index -gt 0) -and -not $script:Running
    $last = $flows[$script:Flow].Count - 2
    if ($name -eq 'run') { $btnNext.Visible = $false }
    else {
        $btnNext.Visible = $true
        $btnNext.Text = if ($script:Index -eq $last) { $(if ($script:Flow -eq 'export') { 'Export' } else { 'Install' }) } else { 'Next >' }
    }
}

function Get-ExportConn { New-Conn $eHost.Text ([int]$ePort.Text) $eDb.Text $eUser.Text $ePass.Text }
function Get-TargetConn { New-Conn $tHost.Text ([int]$tPort.Text) $tMaint.Text $tAdmin.Text $tAdminPass.Text }

function Test-Port([System.Windows.Forms.TextBox]$Box) {
    $value = 0
    if (-not [int]::TryParse($Box.Text.Trim(), [ref]$value) -or $value -lt 1 -or $value -gt 65535) { throw 'The port must be a number between 1 and 65535.' }
}

$eTest.Add_Click({
    try {
        Test-Port $ePort
        Set-Status $eStatus 'Connecting...' 'busy'
        $info = Test-PgConnection (Get-ExportConn)
        $counts = Get-TableCounts (Get-ExportConn) $eSchema.Text.Trim()
        $rows = 0; foreach ($value in $counts.Values) { $rows += $value }
        Set-Status $eStatus ("Connected - PostgreSQL {0}. Schema '{1}' has {2} tables and {3:N0} rows." -f $info.Version, $eSchema.Text.Trim(), $counts.Count, $rows) 'ok'
    } catch { Set-Status $eStatus $_.Exception.Message 'error' }
})
$tTest.Add_Click({
    try {
        Test-Port $tPort
        Set-Status $tStatus 'Connecting...' 'busy'
        $info = Test-PgConnection (Get-TargetConn)
        $notes = @()
        if ($info.Superuser) { $notes += 'superuser' } else {
            if (-not $info.CreateRole) { $notes += 'cannot create logins' }
            if (-not $info.CreateDb) { $notes += 'cannot create databases' }
        }
        $kind = if ($info.CreateRole -and $info.CreateDb -and $info.VersionNum -ge 120000) { 'ok' } else { 'error' }
        Set-Status $tStatus ("Connected - PostgreSQL {0}{1}" -f $info.Version, $(if ($notes.Count) { ' (' + ($notes -join ', ') + ')' })) $kind
    } catch { Set-Status $tStatus $_.Exception.Message 'error' }
})
$eBrowse.Add_Click({
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = 'Where to save the package'
    if ($dialog.ShowDialog($form) -eq 'OK') { $eOut.Text = $dialog.SelectedPath }
})

# Validates the page being left; returns $false to stay on it.
function Confirm-Page([string]$Name) {
    try {
        switch ($Name) {
            'welcome' { $script:Flow = if ($rbInstall.Checked) { 'install' } else { 'export' } }
            'exp-source' {
                Test-Port $ePort
                Assert-Identifier $eSchema.Text.Trim() 'Schema'
                Set-Status $eStatus 'Checking the connection...' 'busy'
                $info = Test-PgConnection (Get-ExportConn)
                Set-Status $eStatus "Connected - PostgreSQL $($info.Version)" 'ok'
            }
            'exp-options' { if (-not $eOut.Text.Trim()) { throw 'Choose a folder for the package.' } }
            'ins-package' { if (-not $script:SelectedPackage) { throw 'Choose a package, or use Browse to open its manifest.json.' } }
            'ins-target' {
                Test-Port $tPort
                Set-Status $tStatus 'Checking the connection...' 'busy'
                $info = Test-PgConnection (Get-TargetConn)
                if (-not ($info.CreateRole -and $info.CreateDb)) { throw "User '$($tAdmin.Text)' must be allowed to create logins and databases." }
                if ($info.VersionNum -lt 120000) { throw "PostgreSQL $($info.Version) is too old; version 12 or later is required." }
                Set-Status $tStatus "Connected - PostgreSQL $($info.Version)" 'ok'
                if ($dName.Text -eq 'swift_screening' -and $script:SelectedPackage) { $dName.Text = $script:SelectedPackage.Manifest.source.database }
            }
            'ins-database' {
                Assert-Identifier $dName.Text.Trim() 'Database name'
                Assert-Identifier $dUser.Text.Trim() 'Application user'
                if ($dPass.Text.Length -lt 8) { throw 'The application password must have at least 8 characters.' }
                if ($dPass.Text -ne $dPass2.Text) { throw 'The two passwords are not the same.' }
                if ($dConfig.Checked -and -not (Test-Path -LiteralPath (Join-Path $dFolder.Text 'config\app_config.json'))) {
                    throw 'The SWIFT app folder must contain config\app_config.json. Untick the option or choose the right folder.'
                }
                if ($dReplace.Checked) {
                    $answer = [System.Windows.Forms.MessageBox]::Show($form,
                        "If '$($dName.Text.Trim())' already exists on $($tHost.Text), ALL of its data will be deleted and replaced by the package.`n`nContinue?",
                        'Replace database', 'YesNo', 'Warning')
                    if ($answer -ne 'Yes') { return $false }
                }
            }
        }
        return $true
    } catch {
        Show-Error $_.Exception.Message
        return $false
    }
}

function Start-Run {
    $script:Running = $true
    $script:LogBox.Clear()
    $btnBack.Enabled = $false; $btnCancel.Enabled = $false
    $form.Cursor = [System.Windows.Forms.Cursors]::WaitCursor
    try {
        if ($script:Flow -eq 'export') {
            Start-LogFile (Join-Path $script:Root 'logs') 'export'
            $folder = Invoke-Export (Get-ExportConn) $eSchema.Text.Trim() $eOut.Text.Trim() (-not $eSessions.Checked) (-not $eData.Checked)
            $script:OpenTarget = $folder
            Write-Log 'Next: copy this wizard folder (with "packages") to the other computer and run "Start Database Wizard" there.' 'ok'
            $script:ProgressLabel.Text = 'Export finished - the package is ready.'
        } else {
            Start-LogFile (Join-Path $script:Root 'logs') 'install'
            $configFolder = if ($dConfig.Checked) { $dFolder.Text.Trim() } else { '' }
            $result = Invoke-Install $script:SelectedPackage (Get-TargetConn) $tMaint.Text.Trim() $dName.Text.Trim() $dUser.Text.Trim() $dPass.Text $dReplace.Checked $configFolder
            $script:OpenTarget = if ($configFolder) { Join-Path $configFolder 'config' } else { $script:SelectedPackage.Folder }
            $script:ProgressLabel.Text = ("Installation finished - {0} tables, {1:N0} rows, all checked." -f $result.Tables, $result.Rows)
        }
        $script:ProgressLabel.ForeColor = [System.Drawing.Color]::FromArgb(22, 120, 60)
        $rOpen.Visible = $true
        $titleLabel.Text = if ($script:Flow -eq 'export') { 'Export - finished' } else { 'Install - finished' }
        $subLabel.Text = if ($script:Flow -eq 'export') { 'The package is ready to copy to the other environment.' } else { 'The database is installed and every table was checked.' }
        $script:Finished = $true
    } catch {
        Write-Log $_.Exception.Message 'error'
        $script:ProgressLabel.Text = 'Stopped: ' + $_.Exception.Message
        $script:ProgressLabel.ForeColor = [System.Drawing.Color]::FromArgb(180, 35, 24)
        $btnBack.Enabled = $true
    } finally {
        $script:Running = $false
        $rLog.Visible = [bool]$script:LogFile
        $btnCancel.Enabled = $true; $btnCancel.Text = 'Close'
        $form.Cursor = [System.Windows.Forms.Cursors]::Default
    }
}

$btnNext.Add_Click({
    $name = $flows[$script:Flow][$script:Index]
    if (-not (Confirm-Page $name)) { return }
    $script:Index++
    Show-Page
    if ($flows[$script:Flow][$script:Index] -eq 'run') { Start-Run; $btnBack.Enabled = -not $script:Finished }
})
$btnBack.Add_Click({
    if ($script:Index -gt 0 -and -not $script:Running) {
        $script:Index--
        $script:ProgressBar.Value = 0; $script:ProgressLabel.Text = 'Ready'; $script:ProgressLabel.ForeColor = [System.Drawing.SystemColors]::ControlText
        $rOpen.Visible = $false; $rLog.Visible = $false; $script:Finished = $false
        Show-Page
    }
})
$btnCancel.Add_Click({ $form.Close() })
$form.Add_FormClosing({ param($sender, $e) if ($script:Running) { $e.Cancel = $true } })

Show-Page
[void]$form.ShowDialog()

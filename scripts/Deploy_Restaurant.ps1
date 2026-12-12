<#
.SYNOPSIS
    Deploys the Restaurant app from the lab (WSL) to the staging VM.
 
.DESCRIPTION
    -Mode Update     New code only. The VM database and media are NOT touched.
                     (Migrations still run when the web container starts.)
    -Mode Snapshot   Saves the lab database + media as the "demo master".
                     Lab only: no SSH, no VM changes. Refuses a database that has
                     orders / tills / days unless -Force is given.
    -Mode Reset      New code + the VM database and media are replaced by the demo master.
                     A rollback backup of the VM is taken first and kept for 30 days.
 
    Typical use:
        .\Deploy_Restaurant.ps1 -Mode Update                (ship a new feature)
        .\Deploy_Restaurant.ps1 -Mode Snapshot              (after the lab demo data is clean)
        .\Deploy_Restaurant.ps1 -Mode Reset                 (before the next restaurant owner)
 
    -ValidateOnly    Build + checks on the lab, then stop. No SSH, no VM changes.
    -RunTests        Also run the full test suite (finance accounts restaurant). Slow.
    -RequireClean    Abort if the lab working tree has uncommitted changes
                     (the working tree is what gets shipped, not the last commit).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Update', 'Reset', 'Snapshot')]
    [string]$Mode,
    [switch]$RunTests,
    [switch]$RequireClean,
    [switch]$ValidateOnly,
    [switch]$Force
)
 
$ErrorActionPreference = 'Stop'
 
# ----------------------------------------------------------------- settings
$wslDistribution = 'Ubuntu'
$sourcePath      = '/home/sherif/store-system-clean'
$composeProject  = 'restaurant-clean-fresh'
$compose         = "docker compose -p $composeProject -f compose.restaurant.yaml"
$snapshotDir     = '/home/sherif/demo-master'
$sshTarget       = 'it@35.209.26.55'
$remoteHome      = '/home/it'
$remoteAppPath   = "$remoteHome/tallybox-review"
$publicUrl       = 'https://tallybox.goldenpyramidstravels.com'
 
$deploymentId     = [guid]::NewGuid().ToString('N')
$remoteStageDir   = "$remoteHome/_deploy_$deploymentId"
$remoteScriptPath = "$remoteHome/Deploy_Restaurant_Remote_$deploymentId.sh"
$remoteScript     = Join-Path $PSScriptRoot 'Deploy_Restaurant_Remote.sh'
$stageDir         = Join-Path $env:TEMP "restaurant_deploy_$deploymentId"
$sshOptions       = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=60')
 
$clock = [Diagnostics.Stopwatch]::StartNew()
$remoteTouched = $false
 
# ---------------------------------------------------------------- helpers
function Show-Step {
    param([string]$Text)
    Write-Host ('[{0:mm\:ss}] {1}' -f $clock.Elapsed, $Text) -ForegroundColor Cyan
}
 
function Invoke-WslCommand {
    param([Parameter(Mandatory = $true)][string]$Command)
    & wsl.exe -d $wslDistribution -- bash -lc $Command | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "WSL command failed (exit $LASTEXITCODE): $Command" }
}
 
function Invoke-WslCapture {
    param([Parameter(Mandatory = $true)][string]$Command)
    $output = & wsl.exe -d $wslDistribution -- bash -lc $Command
    if ($LASTEXITCODE -ne 0) { throw "WSL command failed (exit $LASTEXITCODE): $Command" }
    return $output
}
 
function Invoke-CheckedCommand {
    param([Parameter(Mandatory = $true)][string]$Command, [Parameter(Mandatory = $true)][string[]]$Arguments)
    & $Command @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Command failed (exit $LASTEXITCODE)." }
}
 
function Convert-WindowsPathToWslPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    $driveRoot = [IO.Path]::GetPathRoot($Path)
    if (-not $driveRoot -or $driveRoot.Length -lt 2) { throw "Could not resolve the Windows drive for: $Path" }
    $letter = $driveRoot.Substring(0, 1).ToLowerInvariant()
    return "/mnt/$letter/" + $Path.Substring($driveRoot.Length).Replace('\', '/')
}
 
function Get-Sha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
 
function ConvertTo-ShQuoted {
    param([Parameter(Mandatory = $true)][string]$Text)
    return "'" + $Text.Replace("'", "'\''") + "'"
}
 
# POS data counters, identical to the ones the VM script compares after a reset.
$metricsCode = "from products.models import MajorCategory, Category; from restaurant.models import RestaurantMenuItem; from parties.models import Party; print('METRICS=%s|%s|%s|%s' % (MajorCategory.objects.filter(is_active=True).count(), Category.objects.filter(is_active=True, major_category__isnull=False).count(), RestaurantMenuItem.objects.filter(is_available=True, product__is_active=True, category__is_active=True).count(), Party.objects.filter(is_active=True, party_type__in=('CUSTOMER', 'BOTH')).count()))"
$activityCode = "from django.apps import apps; print('ACTIVITY=%d|%d|%d' % tuple(apps.get_model(a, m).objects.count() for a, m in (('restaurant', 'RestaurantOrder'), ('finance', 'TillSession'), ('finance', 'EndOfDay'))))"
 
function Get-LabValue {
    param([string]$PythonCode, [string]$Prefix)
    $quoted = ConvertTo-ShQuoted $PythonCode
    $lines = Invoke-WslCapture "cd $sourcePath && $compose run --rm --no-deps -T web python manage.py shell -c $quoted"
    $hit = $lines | Where-Object { $_ -match ('^' + $Prefix + '=') } | Select-Object -Last 1
    if (-not $hit) { throw "Could not read $Prefix from the lab application." }
    return ($hit -replace ('^' + $Prefix + '='), '').Trim()
}
 
function Assert-LabServicesRunning {
    param([string[]]$Required)
    $running = & wsl.exe -d $wslDistribution -- bash -lc "cd $sourcePath && $compose ps --services --status running"
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the lab services. Start Docker Desktop and WSL first.' }
    foreach ($name in $Required) {
        if ($running -notcontains $name) { throw "Lab service '$name' is not running (docker compose project $composeProject)." }
    }
}
 
# ------------------------------------------------------------------- modes
function Invoke-LabChecks {
    Show-Step 'Building the web image on the lab and running Django checks'
    Invoke-WslCommand "cd $sourcePath && $compose build web"
    Invoke-WslCommand "cd $sourcePath && $compose run --rm --no-deps -T web python manage.py check"
    Invoke-WslCommand "cd $sourcePath && $compose run --rm --no-deps -T web python manage.py makemigrations --check --dry-run"
    if ($RunTests) {
        Show-Step 'Running the test suite (finance accounts restaurant) - this takes a while'
        Assert-LabServicesRunning @('db')
        Invoke-WslCommand "cd $sourcePath && $compose run --rm --no-deps -T web python manage.py test finance accounts restaurant --noinput"
    }
    else {
        Write-Host 'Tests skipped (use -RunTests to run them).' -ForegroundColor Yellow
    }
}
 
function Show-TreeState {
    $commit = (Invoke-WslCapture "cd $sourcePath && git rev-parse --short HEAD && git branch --show-current") -join ' on '
    $dirty = @(Invoke-WslCapture "cd $sourcePath && git status --porcelain | grep -v 'sqlite3' || true" | Where-Object { $_ })
    Write-Host "Lab source: $commit ; uncommitted changes (excluding sqlite): $($dirty.Count)"
    if ($dirty.Count -gt 0) {
        $dirty | Select-Object -First 8 | ForEach-Object { Write-Host "   $_" -ForegroundColor Yellow }
        if ($RequireClean) { throw 'Working tree is not clean and -RequireClean was given.' }
        Write-Host 'The WORKING TREE (including these changes) will be shipped, not the last commit.' -ForegroundColor Yellow
    }
}
 
function Invoke-Snapshot {
    Show-Step 'Checking the lab database'
    Assert-LabServicesRunning @('db')
    $activity = Get-LabValue $activityCode 'ACTIVITY'
    Write-Host "Lab activity rows (orders|tills|end-of-day): $activity"
    if ($activity -ne '0|0|0' -and -not $Force) {
        throw "The lab database contains test activity ($activity). A demo master must be clean. Clean the demo data first, or use -Force to snapshot it anyway."
    }
 
    Show-Step 'Reading demo data counters'
    $metrics = Get-LabValue $metricsCode 'METRICS'
    $mediaFilesText = (Invoke-WslCapture "cd $sourcePath && $compose run --rm --no-deps -T web sh -c 'find /app/media -type f | wc -l'" | Select-Object -Last 1).ToString().Trim()
    if ($mediaFilesText -notmatch '^\d+$') { throw "Could not count lab media files: $mediaFilesText" }
    $commit = (Invoke-WslCapture "cd $sourcePath && git rev-parse --short HEAD") | Select-Object -First 1
 
    Show-Step "Writing the snapshot to $snapshotDir"
    Invoke-WslCommand "mkdir -p $snapshotDir && cd $snapshotDir && rm -f demo.dump.tmp demo.media.tar.gz.tmp"
    Invoke-WslCommand "cd $sourcePath && $compose exec -T db pg_dump -U restaurant_test -d restaurant_test -Fc > $snapshotDir/demo.dump.tmp && test -s $snapshotDir/demo.dump.tmp"
    Invoke-WslCommand "docker run --rm -v ${snapshotDir}/demo.dump.tmp:/tmp/demo.dump:ro --entrypoint pg_restore postgres:17 --list /tmp/demo.dump >/dev/null"
    Invoke-WslCommand "cd $sourcePath && $compose run --rm --no-deps -T web tar -czf - -C /app/media . > $snapshotDir/demo.media.tar.gz.tmp && tar -tzf $snapshotDir/demo.media.tar.gz.tmp >/dev/null"
 
    # Keep the previous snapshot as a safety copy, then publish the new one.
    Invoke-WslCommand "cd $snapshotDir && mkdir -p previous && for f in demo.dump demo.media.tar.gz demo.meta demo.sha256; do if [ -f `$f ]; then mv -f `$f previous/; fi; done; mv demo.dump.tmp demo.dump && mv demo.media.tar.gz.tmp demo.media.tar.gz"
    $created = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    Invoke-WslCommand "cd $snapshotDir && printf 'METRICS=%s\nMEDIA_FILES=%s\nACTIVITY=%s\nCOMMIT=%s\nCREATED=%s\n' '$metrics' '$mediaFilesText' '$activity' '$commit' '$created' > demo.meta && sha256sum demo.dump demo.media.tar.gz > demo.sha256 && cat demo.meta"
    Write-Host ''
    Write-Host "Demo master saved in $snapshotDir (WSL)." -ForegroundColor Green
}
 
function Get-SnapshotInfo {
    Show-Step 'Checking the demo master'
    Invoke-WslCommand "cd $snapshotDir && test -s demo.dump && test -s demo.media.tar.gz && test -s demo.meta && sha256sum --check --status demo.sha256"
    $info = @{}
    foreach ($line in (Invoke-WslCapture "cat $snapshotDir/demo.meta")) {
        if ($line -match '^([A-Z_]+)=(.*)$') { $info[$Matches[1]] = $Matches[2].Trim() }
    }
    if ($info['METRICS'] -notmatch '^\d+\|\d+\|\d+\|\d+$' -or $info['MEDIA_FILES'] -notmatch '^\d+$') {
        throw 'demo.meta is damaged. Take a new snapshot.'
    }
    Write-Host "Demo master: created $($info['CREATED']) from commit $($info['COMMIT']); metrics $($info['METRICS']); media files $($info['MEDIA_FILES'])"
    return $info
}
 
function Invoke-VmDeployment {
    foreach ($commandName in @('wsl.exe', 'ssh.exe', 'scp.exe')) {
        if (-not (Get-Command $commandName -ErrorAction SilentlyContinue)) { throw "Required command not found: $commandName" }
    }
    if (-not (Test-Path -LiteralPath $remoteScript)) { throw "Deployment helper is missing: $remoteScript" }
 
    Show-TreeState
    $snapshot = $null
    if ($Mode -eq 'Reset') { $snapshot = Get-SnapshotInfo }
 
    Invoke-LabChecks
    if ($ValidateOnly) {
        Write-Host 'Validation finished. No SSH connection and no VM changes were made.' -ForegroundColor Green
        return
    }
 
    Show-Step "Checking SSH access to $sshTarget"
    Invoke-CheckedCommand 'ssh.exe' ($sshOptions + @($sshTarget,
        "test -d $remoteAppPath && test -s $remoteAppPath/.restaurant-review.env && sudo -n docker inspect tallybox-review-web-1 >/dev/null && sudo -n docker inspect tallybox-review-db-1 >/dev/null && command -v rsync >/dev/null"))
 
    if ($Mode -eq 'Reset') {
        Write-Host ''
        Write-Host 'WARNING: the database and media on the VM will be REPLACED by the demo master.' -ForegroundColor Red
        Write-Host 'A rollback backup of the current VM data is kept for 30 days.'
        $answer = Read-Host 'Type RESET to continue'
        if ($answer -cne 'RESET') { Write-Host 'Cancelled. Nothing was changed.'; return }
    }
 
    New-Item -ItemType Directory -Path $stageDir -Force | Out-Null
    $wslStage = ConvertTo-ShQuoted (Convert-WindowsPathToWslPath $stageDir)
    $archivePath = Join-Path $stageDir 'release.tar.gz'
 
    Show-Step 'Creating the release archive (secrets, sqlite files, docs and caches are excluded)'
    Invoke-WslCommand ("cd $sourcePath && tar --exclude='.git' --exclude='.github' --exclude='.env*' --exclude='*.env' " +
        "--exclude='.restaurant*.env' --exclude='*.sqlite3' --exclude='__pycache__' --exclude='*.pyc' --exclude='*.bak' " +
        "--exclude='.venv' --exclude='venv' --exclude='backups' --exclude='media' --exclude='staticfiles' --exclude='docs' " +
        "--exclude='./scripts/Deploy_Menu.bat' --exclude='./scripts/Deploy_Restaurant.bat' " +
        "--exclude='./scripts/Deploy_Restaurant.ps1' --exclude='./scripts/Deploy_Restaurant_Remote.sh' " +
        "-czf $wslStage/release.tar.gz . && tar -tzf $wslStage/release.tar.gz >/dev/null")
    $archiveHash = Get-Sha256 $archivePath
 
    $remoteArgs = "--mode $($Mode.ToLowerInvariant()) --stage-dir $remoteStageDir --archive-sha $archiveHash"
    if ($Mode -eq 'Reset') {
        Show-Step 'Copying the demo master into the staging folder'
        Invoke-WslCommand "cp $snapshotDir/demo.dump $snapshotDir/demo.media.tar.gz $wslStage/"
        $dbHash = Get-Sha256 (Join-Path $stageDir 'demo.dump')
        $mediaHash = Get-Sha256 (Join-Path $stageDir 'demo.media.tar.gz')
        $remoteArgs += " --db-sha $dbHash --media-sha $mediaHash --metrics '$($snapshot['METRICS'])' --media-files $($snapshot['MEDIA_FILES'])"
    }
 
    # The helper must use LF line endings or bash on the VM will choke on it.
    $helperCopy = Join-Path $stageDir 'Deploy_Restaurant_Remote.sh'
    $helperText = [IO.File]::ReadAllText($remoteScript).Replace("`r`n", "`n")
    [IO.File]::WriteAllText($helperCopy, $helperText, (New-Object Text.UTF8Encoding($false)))
 
    Show-Step 'Uploading to the VM'
    $script:remoteTouched = $true
    Show-Step 'Creating the remote staging directory'
    Invoke-CheckedCommand 'ssh.exe' ($sshOptions + @($sshTarget, "mkdir -m 700 $remoteStageDir"))
    Show-Step ("Uploading release archive ({0:N1} MB)" -f ((Get-Item -LiteralPath $archivePath).Length / 1MB))
    Invoke-CheckedCommand 'scp.exe' @($archivePath, "${sshTarget}:$remoteStageDir/release.tar.gz")
    if ($Mode -eq 'Reset') {
        Show-Step 'Uploading database snapshot'
        Invoke-CheckedCommand 'scp.exe' @((Join-Path $stageDir 'demo.dump'), "${sshTarget}:$remoteStageDir/demo.dump")
        Show-Step 'Uploading media snapshot'
        Invoke-CheckedCommand 'scp.exe' @((Join-Path $stageDir 'demo.media.tar.gz'), "${sshTarget}:$remoteStageDir/demo.media.tar.gz")
    }
    Show-Step 'Uploading remote deployment helper'
    Invoke-CheckedCommand 'scp.exe' @($helperCopy, "${sshTarget}:$remoteScriptPath")
 
    Show-Step "Running the $Mode on the VM"
    Invoke-CheckedCommand 'ssh.exe' ($sshOptions + @($sshTarget, "bash $remoteScriptPath $remoteArgs"))
 
    Write-Host ''
    Write-Host "$Mode completed in $($clock.Elapsed.ToString('mm\:ss'))." -ForegroundColor Green
    Write-Host $publicUrl
}
 
# -------------------------------------------------------------------- main
try {
    if ($Mode -eq 'Snapshot') {
        Invoke-Snapshot
    }
    else {
        Invoke-VmDeployment
    }
}
finally {
    if ($remoteTouched) {
        try {
            & ssh.exe @sshOptions $sshTarget "rm -rf $remoteStageDir; rm -f $remoteScriptPath" 2>$null
        }
        catch { Write-Warning "Could not clean the VM staging folder: $_" }
    }
    if (Test-Path -LiteralPath $stageDir) { Remove-Item -LiteralPath $stageDir -Recurse -Force }
}

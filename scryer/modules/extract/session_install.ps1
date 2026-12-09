# Sets up the on-demand task `scryer sync --hotfixes` uses to copy a running
# client's session hotfix cache (session.py). Called elevated by
# `scryer hotfix session-copy install`. It:
#   1. creates the task folder, owned by Administrators, writable only by
#      Administrators and SYSTEM, readable by Users, with an out\ folder,
#   2. writes session_copy.ps1 there with the client folder filled in,
#   3. registers the task to run that script as SYSTEM (no window opens over
#      the game), limited to 3 minutes, one run at a time,
#   4. lets the given user (SID) start the task without elevation.
param(
    [Parameter(Mandatory)][string]$Client,
    [Parameter(Mandatory)][string]$UserSid,
    [Parameter(Mandatory)][string]$Template,
    [Parameter(Mandatory)][string]$TaskPath,
    [Parameter(Mandatory)][string]$Dir
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath (Join-Path $Client 'Cache\ADB'))) { throw "not a client folder: $Client" }
if ($UserSid -notmatch '^S-1-[0-9-]+$') { throw "not a SID: $UserSid" }
$Out = Join-Path $Dir 'out'
New-Item -ItemType Directory -Force -Path $Out | Out-Null
& icacls $Dir /setowner '*S-1-5-32-544' /T /C | Out-Null
if ($LASTEXITCODE -ne 0) { throw "icacls /setowner failed ($LASTEXITCODE)" }
& icacls $Dir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' /T /C | Out-Null
if ($LASTEXITCODE -ne 0) { throw "icacls failed ($LASTEXITCODE)" }

$Client = (Resolve-Path -LiteralPath $Client).Path
$script = Join-Path $Dir 'session_copy.ps1'
$tpl = Get-Content -LiteralPath $Template -Raw
Set-Content -LiteralPath $script -Value ($tpl.Replace('__CLIENT__', $Client.Replace("'", "''"))) -Encoding UTF8

$name = $TaskPath.TrimStart('\')
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`""
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -MultipleInstances IgnoreNew -Priority 7
Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Principal $principal -Settings $settings `
    -Description 'On demand: copies the running WoW Forever client''s locked session hotfix cache through a shadow copy, for scryer sync --hotfixes.' -Force | Out-Null

$svc = New-Object -ComObject Schedule.Service
$svc.Connect()
$task = $svc.GetFolder('\').GetTask($name)
$sd = $task.GetSecurityDescriptor(4)   # DACL
if ($sd -notmatch [regex]::Escape(";;;$UserSid)")) { $sd += "(A;;GRGX;;;$UserSid)" }
$task.SetSecurityDescriptor($sd, 0)
"installed: task $TaskPath, folder $Dir, client $Client, startable by $UserSid"

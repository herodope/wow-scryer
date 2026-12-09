# Sets up the on-demand task `scryer sync --hotfixes` uses to copy a running
# client's session hotfix cache (session.py). Called elevated by
# `scryer hotfix session-copy install`, with an environment of system folders
# only (session.py _system_env). It:
#   1. creates <Program Files>\ScryerHotfixSessionCopy\ new, removing an earlier
#      one first. Only administrators can create folders in Program Files, so no
#      other account can plant the folder or its contents beforehand. The folder
#      and work\ are open to Administrators and SYSTEM only; out\ is also
#      readable by the given user,
#   2. copies session_copy.ps1 there unchanged, and the client folder into
#      client.txt beside it (data the script reads, never code),
#   3. registers the task fresh to run that script as SYSTEM (no window opens
#      over the game), limited to 3 minutes, one run at a time,
#   4. sets the task's access rules: Administrators and SYSTEM, and the given
#      user may read and start it.
# System programs and folders come from the kernel or HKLM, never from
# environment variables, and modules are loaded by absolute path.
# It refuses to run when an account other than Administrators, SYSTEM,
# TrustedInstaller or the installing administrator can change Scryer's own
# files, the folders Python loads code from, or any folder above them (a
# folder above can be renamed and replaced). This is a tripwire for a setup
# that others could exploit, not a protection for this run: code that was
# already changed has run as administrator before this check.
param(
    [Parameter(Mandatory)][string]$Client,
    [Parameter(Mandatory)][string]$UserSid,
    [Parameter(Mandatory)][string]$Template,
    [Parameter(Mandatory)][string]$TaskPath,
    [Parameter(Mandatory)][string]$Package,
    [Parameter(Mandatory)][string]$CodePaths     # folders Python loads code from, joined with '|'
)
$ErrorActionPreference = 'Stop'
$Sys32 = [Environment]::SystemDirectory
Import-Module -Name (Join-Path $Sys32 'WindowsPowerShell\v1.0\Modules\ScheduledTasks\ScheduledTasks.psd1')
$ReparsePoint = [IO.FileAttributes]::ReparsePoint

# A user account (local, domain or Microsoft Entra), never a group.
# (session.py also checks with LookupAccountSid that it names a user.)
if ($UserSid -cnotmatch '\A(S-1-5-21(-[0-9]{1,10}){4}|S-1-12-1(-[0-9]{1,10}){4})\z') { throw "not a user account's SID: $UserSid" }
$null = (New-Object System.Security.Principal.SecurityIdentifier $UserSid).Translate([System.Security.Principal.NTAccount])

# The installing administrator: the elevated token's own account. The --sid
# user is trusted only when it is that same account; a different user given
# the task must not be able to change what runs as SYSTEM.
$Installer = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
# Rights that let an account change a file or folder, or what is in it.
$WriteRights = 0x2 -bor 0x4 -bor 0x10 -bor 0x40 -bor 0x100 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000
# Rights on a folder above that let an account rename or replace what is
# under it: delete a child, rewrite its rules, take it over, or (not on a
# drive root) delete or rename the folder itself.
$ReplaceRights = 0x40 -bor 0x40000 -bor 0x80000 -bor 0x10000000
$Trusted = @('S-1-5-32-544', 'S-1-5-18', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464', 'S-1-3-0', $Installer)
function Assert-OnlyTrusted([string]$Path, [int64]$Mask) {
    $acl = Get-Acl -LiteralPath $Path
    foreach ($ace in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
        if ($ace.AccessControlType -ne 'Allow' -or ($ace.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
        $sid = $ace.IdentityReference.Value
        if ($sid -in $Trusted) { continue }
        # App container package and capability SIDs (S-1-15-2/3-...): a sandboxed
        # process needs its own user's access as well, so they give no other
        # account a way in.
        if ($sid -like 'S-1-15-2-*' -or $sid -like 'S-1-15-3-*') { continue }
        if (([int64]$ace.FileSystemRights) -band $Mask) {
            throw "other accounts can change $Path ($sid has $($ace.FileSystemRights)). Put Scryer and Python in folders only administrators and you can change, up to the drive root, then run install again"
        }
    }
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin $Trusted) { throw "$Path is owned by $owner, another account" }
}
function Assert-Safe([string]$Path) {
    # The path itself, and every folder above it up to the drive root.
    Assert-OnlyTrusted $Path $WriteRights
    $p = Split-Path -Parent $Path
    while ($p) {
        $parent = Split-Path -Parent $p
        $isRoot = -not $parent -or $parent -eq $p
        Assert-OnlyTrusted $p ($ReplaceRights -bor $(if ($isRoot) { 0 } else { 0x10000 }))
        if ($isRoot) { break }
        $p = $parent
    }
}
$Package = (Resolve-Path -LiteralPath $Package).Path
Assert-Safe $Package
Get-ChildItem -LiteralPath $Package -Recurse -Force | ForEach-Object { Assert-OnlyTrusted $_.FullName $WriteRights }
Assert-Safe $PSCommandPath
Assert-Safe $Template
foreach ($c in ($CodePaths -split '\|' | Where-Object { $_ })) {
    if (Test-Path -LiteralPath $c) { Assert-Safe (Resolve-Path -LiteralPath $c).Path }
}
# The template is read once, here, after the checks; those bytes are what is installed.
$TemplateBytes = [IO.File]::ReadAllBytes($Template)

function Assert-NoLink([string]$Path) {
    # The path and every folder above it: session_copy.ps1 refuses links too,
    # so a client folder reached through a junction could never be copied.
    $p = $Path
    while ($p) {
        if ((Get-Item -LiteralPath $p -Force).Attributes -band $ReparsePoint) {
            throw "the client path goes through a link or junction ($p); configure the real folder"
        }
        $parent = Split-Path -Parent $p
        if (-not $parent -or $parent -eq $p) { break }
        $p = $parent
    }
}

# session.py passes the long, final path (os.path.realpath), which is what
# the running Wow.exe's path is compared with.
$Client = (Resolve-Path -LiteralPath $Client).Path.TrimEnd('\')
if ($Client.Contains('~')) { throw "pass the client folder's long path, not a short (8.3) one: $Client" }
if (-not (Test-Path -LiteralPath (Join-Path $Client 'Cache\ADB') -PathType Container)) { throw "not a client folder: $Client" }
if (-not (Get-ChildItem -LiteralPath $Client -Filter 'Wow*.exe' -File)) { throw "no Wow*.exe in $Client" }
Assert-NoLink (Join-Path $Client 'Cache\ADB')

$hklm = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
$ProgramFiles = $hklm.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion').GetValue('ProgramFilesDir')
if (-not $ProgramFiles) { throw 'could not read ProgramFilesDir from HKLM' }
$Dir = Join-Path $ProgramFiles 'ScryerHotfixSessionCopy'
$Out = Join-Path $Dir 'out'
$Work = Join-Path $Dir 'work'

# A folder left by an earlier install: Program Files lets only administrators
# create it, but check before removing it anyway.
if (Test-Path -LiteralPath $Dir) {
    $links = @(Get-Item -LiteralPath $Dir -Force) + @(Get-ChildItem -LiteralPath $Dir -Recurse -Force) |
        Where-Object { $_.Attributes -band $ReparsePoint }
    if ($links) { throw "refusing to remove $Dir`: it holds a link or junction ($($links[0].FullName))" }
    $owner = (Get-Acl -LiteralPath $Dir).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin 'S-1-5-32-544', 'S-1-5-18', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464') {
        throw "refusing to reuse $Dir`: its owner $owner is not Administrators, SYSTEM or TrustedInstaller"
    }
    Remove-Item -LiteralPath $Dir -Recurse -Force
}

function New-LockedDir([string]$Path, [string]$Sddl) {
    # Created with exactly these rules, nothing inherited from the parent.
    $sd = New-Object System.Security.AccessControl.DirectorySecurity
    $sd.SetSecurityDescriptorSddlForm($Sddl)
    $null = [IO.Directory]::CreateDirectory($Path, $sd)
    $acl = Get-Acl -LiteralPath $Path
    $got = $acl.GetSecurityDescriptorSddlForm('Access') -replace '^D:[A-Z]*', ''
    $want = $sd.GetSecurityDescriptorSddlForm('Access') -replace '^D:[A-Z]*', ''
    if (-not $acl.AreAccessRulesProtected -or $got -ne $want -or
        $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -ne 'S-1-5-32-544') {
        throw "unexpected access rules on $Path`: $($acl.Sddl)"
    }
}
$Admins = '(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)'
New-LockedDir $Dir "O:BAD:PAI$Admins"
New-LockedDir $Work "O:BAD:PAI$Admins"
# 0x1200a9: read and list. SD on the files only (OIIO): the user can delete the
# copy once read, but cannot create anything in out\.
New-LockedDir $Out "O:BAD:PAI$Admins(A;OICI;0x1200a9;;;$UserSid)(A;OIIO;SD;;;$UserSid)"

$utf8 = New-Object System.Text.UTF8Encoding $false
[IO.File]::WriteAllBytes((Join-Path $Dir 'session_copy.ps1'), $TemplateBytes)
[IO.File]::WriteAllText((Join-Path $Dir 'client.txt'), $Client, $utf8)
$script = Join-Path $Dir 'session_copy.ps1'

$name = $TaskPath.TrimStart('\')
if ($name -notmatch '^[A-Za-z0-9 ._-]+$') { throw "unexpected task name: $TaskPath" }
# Registered fresh, with -Force: any account may create a task of the same
# name in the root folder, before or during the install. Its definition is
# replaced and its access list overwritten below.
if (Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
}
$action = New-ScheduledTaskAction -Execute (Join-Path $Sys32 'WindowsPowerShell\v1.0\powershell.exe') `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory $Dir
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -MultipleInstances IgnoreNew -Priority 7
Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Principal $principal -Settings $settings `
    -Description 'On demand: copies the running WoW Forever client''s locked session hotfix cache through a shadow copy, for scryer sync --hotfixes.' -Force | Out-Null

# The whole access list is replaced, not appended to.
$svc = New-Object -ComObject Schedule.Service
$svc.Connect()
$task = $svc.GetFolder('\').GetTask($name)
$task.SetSecurityDescriptor("D:P(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;$UserSid)", 0)
"installed: task $TaskPath, folder $Dir, client $Client, startable by $UserSid"

# Removes what session_install.ps1 set up. Called elevated by
# `scryer hotfix session-copy uninstall`, with an environment of system folders
# only (session.py _system_env).
param(
    [Parameter(Mandatory)][string]$TaskPath
)
$ErrorActionPreference = 'Stop'
$Sys32 = [Environment]::SystemDirectory
Import-Module -Name (Join-Path $Sys32 'WindowsPowerShell\v1.0\Modules\ScheduledTasks\ScheduledTasks.psd1')
$name = $TaskPath.TrimStart('\')
if ($name -notmatch '^[A-Za-z0-9 ._-]+$') { throw "unexpected task name: $TaskPath" }
if (Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
}
$hklm = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
$ProgramFiles = $hklm.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion').GetValue('ProgramFilesDir')
if (-not $ProgramFiles) { throw 'could not read ProgramFilesDir from HKLM' }
$Dir = Join-Path $ProgramFiles 'ScryerHotfixSessionCopy'
if (Test-Path -LiteralPath $Dir) {
    # Never follow a link out of the folder while removing it.
    $links = @(Get-Item -LiteralPath $Dir -Force) + @(Get-ChildItem -LiteralPath $Dir -Recurse -Force) |
        Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }
    if ($links) { throw "not removing $Dir`: it holds a link or junction ($($links[0].FullName)); remove it by hand" }
    Remove-Item -LiteralPath $Dir -Recurse -Force
}
"removed: task $TaskPath, folder $Dir"

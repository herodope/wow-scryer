# Removes what session_install.ps1 set up. Called elevated by
# `scryer hotfix session-copy uninstall`.
param(
    [Parameter(Mandatory)][string]$TaskPath,
    [Parameter(Mandatory)][string]$Dir
)
$ErrorActionPreference = 'Stop'
$name = $TaskPath.TrimStart('\')
if (Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
}
if (Test-Path -LiteralPath $Dir) { Remove-Item -LiteralPath $Dir -Recurse -Force }
"removed: task $TaskPath, folder $Dir"

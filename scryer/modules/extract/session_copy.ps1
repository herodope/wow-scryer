# Copies the running WoW Forever client's locked session hotfix cache
# (Cache\ADB\<locale>\DBCache.bin<pid>.tmp) through a Volume Shadow Copy
# snapshot, for `scryer sync --hotfixes` (session.py).
#
# Runs as SYSTEM from the on-demand task "\Scryer hotfix session copy".
# `scryer hotfix session-copy install` copies this file into
# %ProgramData%\ScryerHotfixSessionCopy\ (only administrators can write there)
# and fills in the client folder; that copy is the one that runs. It takes no
# arguments: the only file it copies is the session cache of a running process
# under that fixed client folder, and the only place it writes is the out\
# folder next to it.
$ErrorActionPreference = 'Stop'
$Client = '__CLIENT__'
$Out = Join-Path $PSScriptRoot 'out'
$Dest = Join-Path $Out 'session.bin'
$Result = [ordered]@{ started = (Get-Date).ToString('o'); ok = $false }
try {
    $src = Get-ChildItem -LiteralPath (Join-Path $Client 'Cache\ADB') -Directory |
        ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Filter 'DBCache.bin*.tmp' -File } |
        Where-Object { $_.Name -match '^DBCache\.bin(\d+)\.tmp$' -and (Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue) } |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $src) { throw 'no session cache (DBCache.bin<pid>.tmp) of a running process' }
    if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Force }
    $t0 = Get-Date
    $text = & "$env:SystemRoot\System32\esentutl.exe" /y $src.FullName /vss /d $Dest /o 2>&1 | Out-String
    $code = $LASTEXITCODE
    if ($code -ne 0 -or -not (Test-Path -LiteralPath $Dest)) { throw "esentutl exit ${code}: $($text.Trim())" }
    $Result.ok = $true
    $Result.source = $src.FullName
    $Result.size = (Get-Item -LiteralPath $Dest).Length
    $Result.seconds = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
} catch {
    $Result.error = "$_"
}
$Result.finished = (Get-Date).ToString('o')
$Result | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Out 'result.json') -Encoding UTF8

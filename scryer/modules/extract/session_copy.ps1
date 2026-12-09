# Copies the running WoW Forever client's locked session hotfix cache
# (Cache\ADB\<locale>\DBCache.bin<pid>.tmp) through a Volume Shadow Copy
# snapshot, for `scryer sync --hotfixes` (session.py).
#
# Runs as SYSTEM from the on-demand task "\Scryer hotfix session copy".
# `scryer hotfix session-copy install` copies this file unchanged into
# <Program Files>\ScryerHotfixSessionCopy\ (only administrators can create or
# change it), with the client folder in client.txt beside it; that copy is the
# one that runs. It takes no arguments, and the client folder is read as data,
# never pasted into code.
#
# Every account may write to a typical client folder, so nothing found there is
# trusted:
# - no folder from the drive root down to the session file may be a link or a
#   junction, checked before and after the copy;
# - the file's process ID must belong to a running Wow*.exe in the client
#   folder itself (a sanity check only: any account can put an exe there);
# - the copy is taken into work\ (Administrators and SYSTEM only) and must read
#   as a DBCache file, entry by entry, before it is written to out\, which only
#   the installing user (and administrators) can read. Only whole, parsed
#   entries are written: a partly written last entry is left out. A file the
#   path was switched to at the last moment fails that test and is deleted.
$ErrorActionPreference = 'Stop'
$Client = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'client.txt')).Trim()
$Sys32 = [Environment]::SystemDirectory
$Esentutl = Join-Path $Sys32 'esentutl.exe'
$Out = Join-Path $PSScriptRoot 'out'
$Work = Join-Path $PSScriptRoot 'work'
$Staged = Join-Path $Work 'session.bin'
$Dest = Join-Path $Out 'session.bin'
$MaxBytes = 256MB
$ReparsePoint = [IO.FileAttributes]::ReparsePoint
$Result = [ordered]@{ started = (Get-Date).ToString('o'); ok = $false }

function Assert-NoLink([string]$Path) {
    $p = $Path
    while ($p) {
        if ((Get-Item -LiteralPath $p -Force).Attributes -band $ReparsePoint) { throw "a link or junction in the path: $p" }
        $parent = Split-Path -Parent $p
        if (-not $parent -or $parent -eq $p) { break }
        $p = $parent
    }
}

function Test-ClientProcess([int]$ProcessId) {
    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $proc -or -not $proc.Path) { return $false }
    return ((Split-Path -Parent $proc.Path) -eq $Client) -and ((Split-Path -Leaf $proc.Path) -match '^Wow[A-Za-z]*\.exe$')
}

function Get-WholeEntries([byte[]]$Data) {
    # The length of the copy up to its last whole entry, or -1 when it is not
    # a DBCache file. The format of capture.py: a 44-byte header (magic XFTH,
    # format 9), then 32-byte entry headers (magic XFTH, ..., body size at
    # offset 24) each followed by its body. The last entry may still be being
    # written; it is left out, as session.py whole_entries does.
    if ($Data.Length -lt 44 -or [Text.Encoding]::ASCII.GetString($Data, 0, 4) -ne 'XFTH' -or
        [BitConverter]::ToInt32($Data, 4) -ne 9) { return -1 }
    $off = [int64]44
    while ($off + 32 -le $Data.Length) {
        if ([Text.Encoding]::ASCII.GetString($Data, $off, 4) -ne 'XFTH') { return -1 }
        $size = [BitConverter]::ToInt32($Data, $off + 24)
        if ($size -lt 0) { return -1 }
        if ($off + 32 + $size -gt $Data.Length) { break }
        $off += 32 + [int64]$size
    }
    return $off
}

try {
    if (Test-Path -LiteralPath $Staged) { Remove-Item -LiteralPath $Staged -Force }
    if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Force }
    $adb = Join-Path $Client 'Cache\ADB'
    Assert-NoLink $adb
    $src = Get-ChildItem -LiteralPath $adb -Directory -Force |
        Where-Object { $_.Name -match '^[A-Za-z]{4}$' -and -not ($_.Attributes -band $ReparsePoint) } |
        ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Filter 'DBCache.bin*.tmp' -File -Force } |
        Where-Object { $_.Name -match '^DBCache\.bin([0-9]{1,9})\.tmp$' -and -not ($_.Attributes -band $ReparsePoint) -and
                       (Test-ClientProcess ([int]$Matches[1])) } |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $src) { throw 'no session cache (DBCache.bin<pid>.tmp) of a running Wow*.exe in the client folder' }
    if ($src.Length -gt $MaxBytes) { throw "$($src.Name) is larger than $MaxBytes bytes" }
    Assert-NoLink $src.FullName
    $t0 = Get-Date
    # With 'Stop', PowerShell 5.1 throws on a native program's first stderr line.
    $ErrorActionPreference = 'Continue'
    $text = & $Esentutl /y $src.FullName /vss /d $Staged /o 2>&1 | Out-String
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    Assert-NoLink $src.FullName
    if ($code -ne 0 -or -not (Test-Path -LiteralPath $Staged)) { throw "esentutl exit ${code}: $($text.Trim())" }
    if ((Get-Item -LiteralPath $Staged).Length -gt $MaxBytes) { throw "the copy is larger than $MaxBytes bytes" }
    $data = [IO.File]::ReadAllBytes($Staged)
    $whole = Get-WholeEntries $data
    if ($whole -lt 44) { throw "the copy of $($src.Name) is not a DBCache file" }
    $fs = [IO.File]::Open($Dest, 'CreateNew', 'Write', 'None')   # a new file: out\'s access rules
    try { $fs.Write($data, 0, [int]$whole) } finally { $fs.Dispose() }
    $Result.ok = $true
    $Result.source = $src.FullName
    $Result.size = $whole
    $Result.trimmed = $data.Length - $whole
    $Result.seconds = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
} catch {
    $Result.error = "$_"
} finally {
    if (Test-Path -LiteralPath $Staged) { Remove-Item -LiteralPath $Staged -Force -ErrorAction SilentlyContinue }
}
$Result.finished = (Get-Date).ToString('o')
# Written beside and then moved over result.json, so a reader never sees half a file.
$tmp = Join-Path $Out 'result.json.part'
$Result | ConvertTo-Json | Set-Content -LiteralPath $tmp -Encoding UTF8
Move-Item -LiteralPath $tmp -Destination (Join-Path $Out 'result.json') -Force

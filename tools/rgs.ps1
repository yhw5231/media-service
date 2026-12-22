param([Parameter(Mandatory=$true)][string]$Pattern, [Parameter(Mandatory=$true)][string]$Path, [int]$Context = 0, [string]$Glob = "*.smali", [int]$Max = 60, [switch]$Files)
$rg = "D:\NET\ai\media-service\temp\tools_bin\rg\ripgrep-14.1.1-x86_64-pc-windows-msvc\rg.exe"
$pf = Join-Path $env:TEMP ("rgpat_" + [guid]::NewGuid().ToString("N") + ".txt")
[System.IO.File]::WriteAllText($pf, $Pattern, (New-Object System.Text.UTF8Encoding($false)))
$argv = @("-n", "--no-messages", "-f", $pf)
if ($Glob) { $argv += @("-g", $Glob) }
if ($Context -gt 0) { $argv += @("-C", "$Context") }
if ($Files) { $argv += "-l" }
$argv += $Path
$out = & $rg @argv 2>&1
Remove-Item -LiteralPath $pf -ErrorAction SilentlyContinue
$out | Select-Object -First $Max
"--- total lines: $($out.Count) ---"

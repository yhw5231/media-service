param([string]$Dexes = "classes7,classes15,classes27,classes18,classes31,classes10,classes5,classes32", [int]$Parallel = 6, [string]$Heap = "2500m")
$ErrorActionPreference = "Continue"
$j = "D:\NET\ai\media-service\tools\jadx\lib\jadx-1.5.1-all.jar"
$src = "D:\NET\ai\media-service\_extract"
$out = "D:\NET\ai\media-service\tools\src"
New-Item -ItemType Directory -Force -Path $out | Out-Null

$list = $Dexes -split ','
$jobs = @()
foreach ($name in $list) {
    $dex = Join-Path $src "$name.dex"
    if (-not (Test-Path -LiteralPath $dex)) { Write-Host "missing $dex"; continue }
    $o = Join-Path $out $name
    if (Test-Path (Join-Path $o "sources")) { Write-Host "skip $name"; continue }
    while ((@($jobs | Where-Object { $_.State -eq 'Running' })).Count -ge $Parallel) {
        Start-Sleep -Milliseconds 400
        $jobs = @($jobs | Where-Object { $_.State -eq 'Running' -or $_.State -eq 'Completed' -or $_.State -eq 'Failed' })
    }
    $jobs += Start-Job -ScriptBlock {
        param($jar, $heap, $dex, $o)
        & java "-Xmx$heap" "-XX:+UseSerialGC" -jar $jar -d $o --no-res --no-imports --no-debug-info $dex 2>&1 | Out-String
    } -ArgumentList $j, $Heap, $dex, $o
    Write-Host "queued $name"
}
$jobs | Wait-Job | Out-Null
foreach ($jb in $jobs) { $r = Receive-Job $jb; if ($r -match 'ERROR') { Write-Host "ERR $($jb.Id): $(($r -split "`n" | Select-Object -Last 2) -join ' ')" }; Remove-Job $jb }
Write-Host "ALL DONE"
Get-ChildItem -LiteralPath $out | ForEach-Object { "$($_.Name): $((Get-ChildItem $_.FullName -Recurse -File -ErrorAction SilentlyContinue).Count) files" }

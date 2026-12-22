param(
  [string[]]$Only
)
$ErrorActionPreference = 'Stop'
$root = 'D:\NET\ai\media-service'
$jar  = Join-Path $root 'temp\tools_bin\baksmali.jar'
$dexDir = Join-Path $root '_apk\dex'
$outRoot = Join-Path $root 'smali_all'
New-Item -ItemType Directory -Force -Path $outRoot | Out-Null

$have = @('classes3','classes5','classes7','classes8','classes18','classes21','classes27','classes29')
$all = Get-ChildItem $dexDir -Filter *.dex | ForEach-Object { $_.BaseName }
if ($Only) { $all = $all | Where-Object { $Only -contains $_ } }

foreach ($n in $all) {
  if ($have -contains $n) { continue }
  $target = Join-Path $outRoot $n
  if (Test-Path (Join-Path $target '.done')) { continue }
  if (Test-Path $target) { Remove-Item -Recurse -Force $target }
  $dex = Join-Path $dexDir "$n.dex"
  $t0 = Get-Date
  & java -jar $jar d $dex -o $target --no-debug-info 2>&1 | Out-Null
  New-Item -ItemType File -Force -Path (Join-Path $target '.done') | Out-Null
  $cnt = (Get-ChildItem $target -Recurse -File -Filter *.smali | Measure-Object).Count
  "[{0:HH:mm:ss}] {1} -> {2} smali ({3:N0}s)" -f (Get-Date), $n, $cnt, ((Get-Date) - $t0).TotalSeconds
}
"ALL DONE"

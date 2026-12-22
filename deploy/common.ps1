# 部署脚本公共函数（被 deploy.ps1 / update.ps1 / bootstrap.ps1 点源引用）
#
# 为什么需要 Invoke-Native：
#   1) Windows PowerShell 5.1 在 $ErrorActionPreference='Stop' 下，原生命令写到 stderr 的
#      任何一行（docker compose 的构建进度就是）都会被当成终止性错误抛出；
#      这里把三条流 `*>` 重定向到临时文件，并在函数内临时把错误偏好设为 SilentlyContinue。
#   2) 需要同时拿到 stdout、stderr 和退出码。
#
# 注意：本文件与其它 .ps1 必须保存为 **UTF-8 with BOM**，
#      否则 PowerShell 5.1 会按系统 ANSI 解码中文，导致语法错误。

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Arguments = @(),
        [switch]$Quiet
    )
    $script:LastNativeOutput = ""
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    $tmp = [System.IO.Path]::GetTempFileName()
    try {
        & $Exe @Arguments *> $tmp
        $code = $LASTEXITCODE
        $script:LastNativeOutput = Get-Content -LiteralPath $tmp -Raw -ErrorAction SilentlyContinue
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        $ErrorActionPreference = $previous
    }
    if (-not $Quiet -and $script:LastNativeOutput -and $script:LastNativeOutput.Trim()) {
        Write-Host $script:LastNativeOutput.TrimEnd()
    }
    return $code
}

function Test-CommandAvailable {
    param([string]$Exe, [string[]]$Arguments = @())
    return (Invoke-Native -Exe $Exe -Arguments $Arguments -Quiet) -eq 0
}

function Read-EnvMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path)) { return $map }
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $text = $line.Trim()
        if (-not $text -or $text.StartsWith("#")) { continue }
        $idx = $text.IndexOf("=")
        if ($idx -lt 1) { continue }
        $map[$text.Substring(0, $idx).Trim()] = $text.Substring($idx + 1).Trim().Trim('"').Trim("'")
    }
    return $map
}

function Wait-ContainerHealthy {
    param([string]$Name = "tvk-replica", [int]$Seconds = 120)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $status = ""
        $previous = $ErrorActionPreference
        $ErrorActionPreference = "SilentlyContinue"
        $tmp = [System.IO.Path]::GetTempFileName()
        try {
            & docker inspect $Name --format '{{.State.Health.Status}}' *> $tmp
            $status = Get-Content -LiteralPath $tmp -Raw -ErrorAction SilentlyContinue
        } finally {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            $ErrorActionPreference = $previous
        }
        if ($status) { $status = $status.Trim() }
        if ($status -eq "healthy") { return "healthy" }
        if ($status -eq "unhealthy") { return "unhealthy" }
        Start-Sleep -Seconds 3
    }
    return "timeout"
}

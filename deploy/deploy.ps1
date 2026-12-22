# 腾讯视频接口复刻服务 —— 一键部署（Windows PowerShell）
#
#   .\deploy\deploy.ps1              # 构建镜像 + 起容器 + 等健康
#   .\deploy\deploy.ps1 -NoBuild     # 不重建镜像（只重启）
#   .\deploy\deploy.ps1 -EnvFile other.env
#
# 端口：容器内 18710，宿主机默认也映射 18710（改 replica/.env 的 TVK_HOST_PORT / TVK_PORT）。
# 幂等：可反复执行；已存在的 .env 与数据卷不会被覆盖。
param(
    [string]$EnvFile = "",
    [switch]$NoBuild,
    [int]$WaitSeconds = 120
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

$Root = Split-Path -Parent $PSScriptRoot
$Replica = Join-Path $Root "replica"
$ComposeFile = "docker-compose.yml"
$EnvPath = if ($EnvFile) { (Resolve-Path -LiteralPath $EnvFile).Path } else { Join-Path $Replica ".env" }

Write-Host "== 腾讯视频接口复刻服务 · 部署 ==" -ForegroundColor Cyan
Write-Host "   仓库目录 : $Root"

# --- 1) 前置检查 ---------------------------------------------------------
if (-not (Test-CommandAvailable docker @("version", "--format", "{{.Server.Version}}"))) {
    throw "Docker 未运行或未安装（docker version 失败）"
}
if (-not (Test-CommandAvailable docker @("compose", "version"))) {
    throw "缺少 Docker Compose v2（docker compose version 失败）"
}

# --- 2) 配置 ------------------------------------------------------------
if (-not (Test-Path -LiteralPath $EnvPath)) {
    Copy-Item -LiteralPath (Join-Path $Replica ".env.example") -Destination $EnvPath
    Write-Host ""
    Write-Host "已生成配置：$EnvPath" -ForegroundColor Yellow
    Write-Host "  ⚠ 请先编辑这两项，再重新执行本脚本：" -ForegroundColor Yellow
    Write-Host "      TVK_PUBLIC_BASE  （手机能访问到的地址，如 http://192.168.1.10:18710）"
    Write-Host "      TVK_ADMIN_USER / TVK_ADMIN_PASS （上线前必须改掉默认值）"
    Write-Host ""
}
$envMap = Read-EnvMap $EnvPath
$port = if ($envMap["TVK_HOST_PORT"]) { $envMap["TVK_HOST_PORT"] } else { "18710" }
$publicBase = if ($envMap["TVK_PUBLIC_BASE"]) { $envMap["TVK_PUBLIC_BASE"] } else { "http://localhost:$port" }
Write-Host "   对外端口 : $port"
Write-Host "   扫码地址 : $publicBase"

# --- 3) 构建并启动 -------------------------------------------------------
Push-Location $Replica
try {
    $composeArgs = @("compose", "--env-file", $EnvPath, "-f", $ComposeFile, "up", "-d")
    if (-not $NoBuild) { $composeArgs += "--build" }
    Write-Host "`n== 启动容器（首次会构建镜像，约 1-3 分钟）==" -ForegroundColor Cyan
    $code = Invoke-Native -Exe docker -Arguments $composeArgs
    if ($code -ne 0) { throw "docker compose up 失败（退出码 $code）" }
} finally {
    Pop-Location
}

# --- 4) 等健康 ----------------------------------------------------------
Write-Host "`n== 等待健康检查 ==" -ForegroundColor Cyan
switch (Wait-ContainerHealthy -Name "tvk-replica" -Seconds $WaitSeconds) {
    "healthy" {
        Write-Host "   容器状态：healthy" -ForegroundColor Green
        Write-Host "`n== 部署完成 ==" -ForegroundColor Green
        Write-Host "   管理后台 : $publicBase/"
        Write-Host "   本机自检 : http://127.0.0.1:$port/api/health"
        Write-Host "   真实 IP  : http://127.0.0.1:$port/api/client-ip"
        exit 0
    }
    "unhealthy" {
        Write-Host "   容器状态：unhealthy" -ForegroundColor Red
        Write-Host "   排查：docker compose -f replica/$ComposeFile logs --tail 80 tvk-replica" -ForegroundColor Red
        exit 1
    }
    default {
        Write-Host "   等待超时（${WaitSeconds}s 内未变 healthy）" -ForegroundColor Yellow
        Write-Host "   排查：docker ps; docker compose -f replica/$ComposeFile logs --tail 80 tvk-replica"
        exit 1
    }
}

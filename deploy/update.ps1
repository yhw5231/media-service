# 腾讯视频接口复刻服务 —— 强制更新（同步远程代码 + 重建 + 健康检查 + 失败自动回滚）
#
#   .\deploy\update.ps1              # 覆盖已跟踪文件的本地改动，重建
#   .\deploy\update.ps1 -SkipPull    # 仅重建，保留本地代码
#   .\deploy\update.ps1 -Force       # 兼容旧用法，默认已强制更新
#
# 回滚：更新前把当前镜像打上 tvk-replica:rollback 标签；
#       更新后健康检查失败会自动把该标签打回主标签并重启。
param(
    [switch]$SkipPull,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

$Root = Split-Path -Parent $PSScriptRoot
$Replica = Join-Path $Root "replica"
$ComposeFile = "docker-compose.yml"
$ImageTag = "tvk-replica:9.04.80.32490"
$RollbackTag = "tvk-replica:rollback"

function Write-Step($text) { Write-Host "`n== $text ==" -ForegroundColor Cyan }

# --- 1) 强制同步远程代码 ------------------------------------------------
Push-Location $Root
try {
    if (-not $SkipPull) {
        Write-Step "强制同步远程代码"
        if ((Invoke-Native -Exe git -Arguments @("rev-parse", "--symbolic-full-name", "@{upstream}") -Quiet) -ne 0) {
            Write-Host "当前分支未配置上游，请先配置跟踪的远程分支后重试。" -ForegroundColor Red
            exit 1
        }
        $upstream = $script:LastNativeOutput.Trim()
        if ((Invoke-Native -Exe git -Arguments @("fetch", "--prune")) -ne 0) {
            Write-Host "git fetch 失败：请检查网络及仓库凭据（PAT / deploy key）。" -ForegroundColor Red
            exit 1
        }
        # 不执行 git clean，保留未跟踪的 .env、数据目录等部署文件。
        if ((Invoke-Native -Exe git -Arguments @("reset", "--hard", $upstream)) -ne 0) {
            Write-Host "强制同步失败，未开始部署，请检查远程分支及文件权限。" -ForegroundColor Red
            exit 1
        }
        Invoke-Native -Exe git -Arguments @("log", "--oneline", "-1", "--format=%h %s") -Quiet | Out-Null
        Write-Host "   当前版本：$($script:LastNativeOutput.Trim())"
    } else {
        Write-Host "   已跳过代码同步，仅重建当前工作区"
    }
} finally {
    Pop-Location
}

# --- 2) 记录回滚点 ------------------------------------------------------
# 用「镜像名:标签」而不是 image ID：containerd/builder 缓存下 image ID 可能在重建后不可按 ID 引用。
Write-Step "记录当前镜像（回滚点）"
$hasRollback = $false
if ((Test-CommandAvailable docker @("image", "inspect", $ImageTag))) {
    if ((Invoke-Native -Exe docker -Arguments @("tag", $ImageTag, $RollbackTag) -Quiet) -eq 0) {
        Write-Host "   已保存：$RollbackTag -> $ImageTag"
        $hasRollback = $true
    }
} else {
    Write-Host "   当前没有 $ImageTag 镜像，跳过回滚点"
}

# --- 3) 重建并启动 ------------------------------------------------------
Write-Step "重建镜像并启动"
& (Join-Path $PSScriptRoot "deploy.ps1")
$deployExit = $LASTEXITCODE
if ($null -eq $deployExit) { $deployExit = 0 }

if ($deployExit -eq 0) {
    Write-Host "`n== 更新完成 ==" -ForegroundColor Green
    exit 0
}

# --- 4) 自动回滚 --------------------------------------------------------
Write-Step "更新失败，尝试回滚"
if (-not $hasRollback) {
    Write-Host "没有可用的回滚镜像，请手动排查。" -ForegroundColor Red
    exit 1
}
Push-Location $Replica
try {
    Invoke-Native -Exe docker -Arguments @("tag", $RollbackTag, $ImageTag) | Out-Null
    Invoke-Native -Exe docker -Arguments @("compose", "-f", $ComposeFile, "up", "-d", "--force-recreate", "--no-build") | Out-Null
    Write-Host "已回滚到上一个镜像并重启；请查看日志确认：" -ForegroundColor Yellow
    Write-Host "   docker compose -f replica/$ComposeFile logs --tail 80 tvk-replica"
} finally {
    Pop-Location
}
exit 1

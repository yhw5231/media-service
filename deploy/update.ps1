# 腾讯视频接口复刻服务 —— 仅更新代码（同步远程代码 + 确保脚本可执行位；不构建、不重启、不自动部署）
#
#   .\deploy\update.ps1              # 覆盖已跟踪文件的本地改动并同步上游，不部署
#   .\deploy\update.ps1 -SkipPull    # 不联网，仅确保脚本可执行位并显示当前版本
#   .\deploy\update.ps1 -Force       # 兼容旧用法，默认已强制更新
#
# 更新完成后再按需另行运行 .\deploy\deploy.ps1 部署上线。
param(
    [switch]$SkipPull,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

$Root = Split-Path -Parent $PSScriptRoot
$ScriptPaths = @(
    "deploy/bootstrap.sh",
    "deploy/deploy.sh",
    "deploy/tmux.sh",
    "deploy/update.sh",
    "replica/relay_agent/build.sh",
    "replica/relay_agent/start.sh"
)

function Write-Step($text) { Write-Host "`n== $text ==" -ForegroundColor Cyan }

Push-Location $Root
try {
    if (-not $SkipPull) {
        Write-Step "同步远程代码（仅更新，不部署）"
        if ((Invoke-Native -Exe git -Arguments @("rev-parse", "--symbolic-full-name", "@{upstream}") -Quiet) -ne 0) {
            Write-Host "当前分支未配置上游，请先配置跟踪的远程分支后重试。" -ForegroundColor Red
            exit 1
        }
        $upstream = $script:LastNativeOutput.Trim()
        if ((Invoke-Native -Exe git -Arguments @("fetch", "--prune")) -ne 0) {
            Write-Host "git fetch 失败：请检查网络及仓库凭据（PAT / deploy key）。" -ForegroundColor Red
            exit 1
        }
        if ((Invoke-Native -Exe git -Arguments @("rev-parse", "HEAD") -Quiet) -ne 0) {
            Write-Host "无法读取当前提交，未执行更新。" -ForegroundColor Red
            exit 1
        }
        $before = $script:LastNativeOutput.Trim()
        # 不执行 git clean，保留未跟踪的 .env、数据目录等部署文件。
        if ((Invoke-Native -Exe git -Arguments @("reset", "--hard", $upstream)) -ne 0) {
            Write-Host "强制同步失败，请检查远程分支及文件权限。" -ForegroundColor Red
            exit 1
        }
        if ((Invoke-Native -Exe git -Arguments @("rev-parse", "HEAD") -Quiet) -ne 0) {
            Write-Host "更新后无法读取当前提交。" -ForegroundColor Red
            exit 1
        }
        $after = $script:LastNativeOutput.Trim()
        if ($before -eq $after) {
            Write-Host "   已是上游最新版本，无需更新"
        } else {
            Write-Host "   代码已更新：$($before.Substring(0, 8)) -> $($after.Substring(0, 8))"
        }
    } else {
        Write-Host "   已跳过代码同步（仅确保脚本可执行位，不部署）"
    }

    # Windows 没有 Unix 执行位；这里确保 Git 索引中的 .sh 保持 100755。
    # Linux/macOS 的工作区权限还会由 update.sh 的 chmod 再兜底恢复。
    $indexArgs = @("update-index", "--chmod=+x", "--") + $ScriptPaths
    if ((Invoke-Native -Exe git -Arguments $indexArgs -Quiet) -ne 0) {
        Write-Host "确保脚本可执行位失败，请检查 Git 索引权限。" -ForegroundColor Red
        exit 1
    }
    Write-Host "   已确保 Git 索引中的 .sh 脚本为可执行模式"
    if ((Invoke-Native -Exe git -Arguments @("log", "--oneline", "-1", "--format=%h %s") -Quiet) -eq 0) {
        Write-Host "   当前版本：$($script:LastNativeOutput.Trim())"
    }
} finally {
    Pop-Location
}

Write-Host "`n== 代码更新完成（未自动部署）==" -ForegroundColor Green
Write-Host "需要上线时请另行执行：.\deploy\deploy.ps1"
exit 0

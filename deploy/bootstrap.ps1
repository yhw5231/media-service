# 部署包引导脚本（Windows）—— 克隆/更新仓库 + 生成配置 + 调起部署
#
# 用法（把整个解压目录拷到目标机器后）：
#   .\bootstrap.ps1                  # 默认装到 D:\media-service
#   .\bootstrap.ps1 -Target E:\media-service    # 自定义目录
#   .\bootstrap.ps1 -SkipConfigure   # 不交互，沿用已有 .env
#
# 之后更新：cd 到仓库目录 → .\deploy\update.ps1    （等价于 git pull + 重建）
param(
    [string]$Target = "D:\media-service",
    [string]$RepoUrl = "https://github.com/yhw5231/media-service.git",
    [switch]$SkipConfigure
)

$ErrorActionPreference = "Stop"

function Write-Step($text) { Write-Host "`n== $text ==" -ForegroundColor Cyan }

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments = @(), [switch]$Quiet)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    $tmp = [System.IO.Path]::GetTempFileName()
    try {
        & $Exe @Arguments *> $tmp
        $code = $LASTEXITCODE
        $output = Get-Content -LiteralPath $tmp -Raw -ErrorAction SilentlyContinue
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        $ErrorActionPreference = $previous
    }
    if (-not $Quiet -and $output -and $output.Trim()) { Write-Host $output.TrimEnd() }
    return $code
}

Write-Step "环境检查"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "未安装 git（https://git-scm.com/download/win）" }
if ((Invoke-Native -Exe docker -Arguments @("version", "--format", "{{.Server.Version}}") -Quiet) -ne 0) {
    throw "Docker 未运行或未安装（Docker Desktop）"
}
if ((Invoke-Native -Exe docker -Arguments @("compose", "version") -Quiet) -ne 0) {
    throw "缺少 Docker Compose v2"
}
Write-Host "   git / docker / compose 均可用"

# --- 1) 克隆或拉取 -------------------------------------------------------
if (Test-Path -LiteralPath (Join-Path $Target ".git")) {
    Write-Step "已有仓库，执行 git pull"
    Push-Location $Target
    try {
        if ((Invoke-Native -Exe git -Arguments @("pull", "--ff-only")) -ne 0) {
            throw "git pull 失败（本地有改动或缺少凭据）"
        }
    } finally { Pop-Location }
} else {
    Write-Step "克隆仓库到 $Target"
    Write-Host "   注：私有仓库需要先有凭据（PAT / 部署密钥），否则会提示输入用户名密码"
    if ((Invoke-Native -Exe git -Arguments @("clone", $RepoUrl, $Target)) -ne 0) {
        throw "git clone 失败。凭据示例：git config --global credential.helper store 后用 PAT 登录一次"
    }
}

$Replica = Join-Path $Target "replica"
$EnvPath = Join-Path $Replica ".env"

# --- 2) 生成/编辑 .env ---------------------------------------------------
if (-not (Test-Path -LiteralPath $EnvPath)) {
    Copy-Item -LiteralPath (Join-Path $Replica ".env.example") -Destination $EnvPath
}

function Set-EnvValue([string]$Path, [string]$Key, [string]$Value) {
    $lines = Get-Content -LiteralPath $Path -Encoding UTF8
    $done = $false
    $out = foreach ($line in $lines) {
        if ($line -match "^\s*$([regex]::Escape($Key))=") { $done = $true; "$Key=$Value" } else { $line }
    }
    if (-not $done) { $out = @($out) + "$Key=$Value" }
    [System.IO.File]::WriteAllLines($Path, $out, (New-Object System.Text.UTF8Encoding($false)))
}

if (-not $SkipConfigure) {
    Write-Step "配置对外地址与管理员账号"
    $lan = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } |
            Select-Object -First 1).IPAddress
    if (-not $lan) { $lan = "127.0.0.1" }
    $defaultBase = "http://${lan}:18710"

    $publicBase = Read-Host "手机扫码访问地址 [$defaultBase]"
    if ([string]::IsNullOrWhiteSpace($publicBase)) { $publicBase = $defaultBase }

    $adminUser = Read-Host "管理员账号 [admin]"
    if ([string]::IsNullOrWhiteSpace($adminUser)) { $adminUser = "admin" }

    $adminPass = Read-Host "管理员密码（留空沿用模板默认，上线前请务必改）"
    if ([string]::IsNullOrWhiteSpace($adminPass)) { $adminPass = "admin888" }

    Set-EnvValue $EnvPath "TVK_PUBLIC_BASE" $publicBase
    Set-EnvValue $EnvPath "TVK_ADMIN_USER" $adminUser
    Set-EnvValue $EnvPath "TVK_ADMIN_PASS" $adminPass
    Write-Host "   已写入 $EnvPath"
}

# --- 3) 调起部署 ---------------------------------------------------------
Write-Step "开始部署（首次构建镜像约 1-3 分钟）"
& (Join-Path $Target "deploy\deploy.ps1")
exit $LASTEXITCODE

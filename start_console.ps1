<#
.SYNOPSIS
    Media Factory 本地 Web 控制台一键启动脚本。
.DESCRIPTION
    自动检测并加载 common\env.ps1（配置 UTF-8 编码并注入 vendor\ffmpeg\bin 与 vendor\deno），
    然后启动 python -m console，或在指定 -Selftest 时运行离线自动化自测。
.EXAMPLE
    .\start_console.ps1
    .\start_console.ps1 -Port 8790 -NoBrowser
    .\start_console.ps1 -Workspace "E:\temp_workspace" -NoBrowser
    .\start_console.ps1 -Selftest
#>
[CmdletBinding()]
param(
    [string]$HostAddr = "127.0.0.1",
    [int]$Port = 8787,
    [string]$Workspace = "",
    [switch]$NoBrowser,
    [switch]$Selftest
)

# 1. 定位仓库根目录并统一配置 UTF-8 控制台编码（兼容 Windows PowerShell 5.1）
$repoRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($repoRoot)) {
    $repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
}

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
try {
    [Console]::InputEncoding = [System.Text.Encoding]::UTF8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
    # 在非交互或重定向输出流场景下设置 Console 编码可能抛出句柄异常，可安全忽略
}

# 2. 自动检测并 dot-source 加载 common\env.ps1
$envScript = Join-Path $repoRoot "common\env.ps1"
if (Test-Path -LiteralPath $envScript) {
    . $envScript
} else {
    Write-Warning "未找到 common\env.ps1，将手动尝试注入 vendor 工具路径。"
    $ffmpegBin = Join-Path $repoRoot "vendor\ffmpeg\bin"
    $denoDir = Join-Path $repoRoot "vendor\deno"
    if (Test-Path -LiteralPath $ffmpegBin) {
        $env:PATH = "$ffmpegBin;" + $env:PATH
    }
    if (Test-Path -LiteralPath $denoDir) {
        $env:PATH = "$denoDir;" + $env:PATH
    }
}

# 确保当前工作目录位于项目根目录
Set-Location -LiteralPath $repoRoot

# 3. 检查 python 命令是否可用
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    Write-Host "[错误] 未在 PATH 中检测到 python 命令，请先安装或配置 Python 3.11+。" -ForegroundColor Red
    exit 1
}

# 4. 离线自测模式
if ($Selftest) {
    Write-Host "正在启动 Media Factory 控制台离线自测 (python -m console.selftest)..." -ForegroundColor Cyan
    & python -m console.selftest
    exit $LASTEXITCODE
}

# 5. 组装启动参数并拉起本地 Web 控制台
$cmdArgs = @("-m", "console", "--host", $HostAddr, "--port", "$Port")
if (-not [string]::IsNullOrWhiteSpace($Workspace)) {
    $cmdArgs += @("--workspace", $Workspace)
}
if ($NoBrowser) {
    $cmdArgs += "--no-browser"
}

Write-Host "正在启动 Media Factory 本地 Web 控制台..." -ForegroundColor Cyan
Write-Host ("执行命令: python " + ($cmdArgs -join " ")) -ForegroundColor DarkGray

& python @cmdArgs
exit $LASTEXITCODE

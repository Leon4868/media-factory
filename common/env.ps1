# 用法：在 media-factory 根目录执行  . .\common\env.ps1
# 作用：仅对当前 PowerShell 会话把 vendor 里的 ffmpeg/ffprobe 加入 PATH，并设置 UTF-8 输出
$root = Split-Path -Parent $PSScriptRoot
$env:PATH = "$root\vendor\ffmpeg\bin;$root\vendor\deno;$root\vendor\biliup;" + $env:PATH
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $root
Write-Host "media-factory 环境已就绪：$root" -ForegroundColor Green

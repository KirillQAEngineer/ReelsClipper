<#
ReelsClipper: установка на Windows одним скриптом (A6).

Запуск из PowerShell в папке проекта (рядом с pyproject.toml):
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -NoScheduler

Что делает: ставит uv и ffmpeg через winget (если их нет), uv sync, ярлык в меню «Пуск»
(reelsclipper app install), автозапуск публикатора в Планировщике заданий
(reelsclipper scheduler install). Повторный запуск безопасен.
Права администратора не нужны. Ollama и ключи скрипт не трогает.
#>
param(
    [switch]$NoScheduler,
    [switch]$NoApp
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not (Test-Path (Join-Path $root 'pyproject.toml'))) {
    throw "Не нашёл pyproject.toml в $root. Запусти скрипт из папки проекта ReelsClipper."
}

function Test-Tool([string]$name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

function Update-SessionPath {
    # winget правит PATH в реестре, а этот сеанс видит старый.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$env:Path;$machine;$user"
}

function Install-WithWinget([string]$tool, [string]$id) {
    if (Test-Tool $tool) {
        Write-Host "$tool уже установлен"
        return
    }
    if (-not (Test-Tool 'winget')) {
        throw "Нет $tool и нет winget. Поставь $tool вручную и запусти скрипт ещё раз."
    }
    Write-Host "Ставлю $tool через winget..."
    winget install --id $id --exact --silent --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { Write-Warning "winget вернул код $LASTEXITCODE для $tool" }
    Update-SessionPath
    if (-not (Test-Tool $tool)) {
        throw "$tool установлен, но не виден в PATH. Открой новое окно PowerShell и запусти скрипт ещё раз."
    }
}

Install-WithWinget 'uv' 'astral-sh.uv'
Install-WithWinget 'ffmpeg' 'Gyan.FFmpeg'
if (-not (Test-Tool 'git')) {
    Write-Warning 'git не найден: окно не сможет обновляться кнопкой «Обновить». Поставь Git for Windows (winget install --id Git.Git).'
}

Write-Host 'uv sync...'
uv sync --locked
if ($LASTEXITCODE -ne 0) { throw 'uv sync не удался' }

if (-not $NoApp) {
    uv run reelsclipper app install
    if ($LASTEXITCODE -ne 0) { throw 'app install не удался' }
}
if (-not $NoScheduler) {
    uv run reelsclipper scheduler install
    if ($LASTEXITCODE -ne 0) { throw 'scheduler install не удался' }
}

uv run reelsclipper doctor
if ($LASTEXITCODE -ne 0) { Write-Warning 'doctor нашёл замечания: см. вывод выше.' }
Write-Host 'Готово. Открой ReelsClipper из меню «Пуск».'

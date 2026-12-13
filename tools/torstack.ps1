<#
.SYNOPSIS
  Liga e desliga o torstack no Windows: serviços em Docker (docker\compose.yml) e a app nativa.

.DESCRIPTION
  torstack.ps1 on       liga o Docker Desktop (se preciso), os 3 containers e a app
  torstack.ps1 off      para a app e os containers (o Docker Desktop fica ligado)
  torstack.ps1 open     on + abre http://localhost:8099
  torstack.ps1 status   estado dos containers e da app
  torstack.ps1 setup    pastas, app.toml, password do qBittorrent, Byparr e indexers no Jackett
  torstack.ps1 logs     últimas linhas do log da app
  torstack.ps1 install  atalhos "Torstack" e "Torstack - desligar" no Menu Iniciar

  Pasta dos dados: $env:TORSTACK_ROOT (por defeito D:\Torstack). Porta da app: $env:TORSTACK_PORT (8099).
  Nada arranca com o Windows.
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet('on', 'off', 'open', 'status', 'setup', 'logs', 'install')]
    [string]$Command = 'status'
)

# 'Continue': no PowerShell 5.1 o stderr do docker com 'Stop' vira erro; vê-se o $LASTEXITCODE
$ErrorActionPreference = 'Continue'
$Repo = Split-Path -Parent $PSScriptRoot
$Root = if ($env:TORSTACK_ROOT) { $env:TORSTACK_ROOT } else { 'D:\Torstack' }
$AppHome = Join-Path $Root 'app'
$Compose = Join-Path $Repo 'docker\compose.yml'
$PidFile = Join-Path $AppHome 'app.pid'
$LogFile = Join-Path $AppHome 'app.log'
$Port = if ($env:TORSTACK_PORT) { [int]$env:TORSTACK_PORT } else { 8099 }
$Url = "http://localhost:$Port"

$env:TORSTACK_ROOT = ($Root -replace '\\', '/')
$env:TORSTACK_HOME = $AppHome
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

function Test-Port([int]$Number) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.ConnectAsync('127.0.0.1', $Number).Wait(500) -and $client.Connected
    } catch { $false } finally { $client.Dispose() }
}

function Test-Docker {
    docker info --format '{{.ServerVersion}}' *> $null
    $LASTEXITCODE -eq 0
}

function Start-DockerDesktop {
    if (Test-Docker) { return }
    Write-Host 'A ligar o Docker Desktop...'
    docker desktop start *> $null
    $deadline = (Get-Date).AddMinutes(3)
    while (-not (Test-Docker)) {
        if ((Get-Date) -gt $deadline) { throw 'O Docker Desktop não arrancou em 3 minutos.' }
        Start-Sleep -Seconds 3
    }
}

function Invoke-Compose([string[]]$Arguments) {
    # o compose escreve o progresso no stderr: em texto simples, sem o vermelho do PowerShell 5.1
    docker compose -f $Compose @Arguments 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($Arguments -join ' ') falhou" }
}

function Get-Python {
    $found = (uv python find 3.13 2>$null)
    if (-not $found) { throw 'Falta o Python 3.13 (uv python install 3.13).' }
    $found.Trim()
}

function Update-Venv {
    # o .venv do repo com as versões do uv.lock; --inexact não tira as ferramentas de desenvolvimento
    uv sync --project $Repo --frozen --no-dev --inexact --quiet
    if ($LASTEXITCODE -ne 0) { throw 'O uv sync falhou (ver acima).' }
}

function Get-AppProcess {
    if (-not (Test-Path $PidFile)) { return $null }
    $id = [int](Get-Content $PidFile -Raw)
    $process = Get-Process -Id $id -ErrorAction SilentlyContinue
    # o PID pode ter sido reutilizado por outro programa depois de um reboot
    if ($process -and $process.ProcessName -like 'python*') { return $process }
    $null
}

function Start-App {
    if (Get-AppProcess) { return }
    if (Test-Port $Port) { throw "Já há outra coisa na porta $Port." }
    Update-Venv
    New-Item -ItemType Directory -Force $AppHome | Out-Null
    # pythonw: sem consola nenhuma; a app escreve o log ela própria (--log)
    $pythonw = Join-Path $Repo '.venv\Scripts\pythonw.exe'
    $process = Start-Process -FilePath $pythonw -PassThru -WorkingDirectory $Repo `
        -ArgumentList @('-X', 'utf8', "`"$(Join-Path $Repo 'torstack_app.py')`"", '--port', $Port, '--log', "`"$LogFile`"")
    Set-Content -Path $PidFile -Value $process.Id -Encoding ascii
    $deadline = (Get-Date).AddSeconds(15)
    while (-not (Test-Port $Port)) {
        if ($process.HasExited -or (Get-Date) -gt $deadline) {
            throw "A app não arrancou: ver $LogFile"
        }
        Start-Sleep -Milliseconds 300
    }
}

function Stop-App {
    $process = Get-AppProcess
    if ($process) { Stop-Process -Id $process.Id -Force }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
}

function Invoke-On {
    New-Item -ItemType Directory -Force $AppHome | Out-Null
    Start-DockerDesktop
    Invoke-Compose @('up', '-d')
    Start-App
    Write-Host "Torstack ligado: $Url"
}

function Invoke-Off {
    Stop-App
    if (Test-Docker) { Invoke-Compose @('stop') }
    Write-Host 'Torstack desligado.'
}

function Show-Status {
    if (Test-Docker) {
        docker compose -f $Compose ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
    } else {
        Write-Host 'Docker Desktop: desligado'
    }
    foreach ($pair in @(@('qBittorrent', 8080), @('Jackett', 9117), @('Byparr', 8191), @('app', $Port))) {
        $state = if (Test-Port $pair[1]) { 'no ar' } else { 'parado' }
        Write-Host ('{0,-12} :{1,-5} {2}' -f $pair[0], $pair[1], $state)
    }
}

function Install-Shortcuts {
    $folder = Join-Path ([Environment]::GetFolderPath('Programs')) 'Torstack'
    New-Item -ItemType Directory -Force $folder | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    foreach ($item in @(@('Torstack', 'open'), @('Torstack - desligar', 'off'))) {
        $link = $shell.CreateShortcut((Join-Path $folder "$($item[0]).lnk"))
        $link.TargetPath = 'powershell.exe'
        $link.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`" $($item[1])"
        $link.WorkingDirectory = $Repo
        $link.IconLocation = 'shell32.dll,175'
        $link.Save()
    }
    Write-Host "Atalhos em $folder"
}

switch ($Command) {
    'on' { Invoke-On }
    'off' { Invoke-Off }
    'open' { Invoke-On; Start-Process $Url }
    'status' { Show-Status }
    'setup' {
        $python = Get-Python
        & $python -X utf8 (Join-Path $Repo 'tools\setup_windows.py') --root $env:TORSTACK_ROOT --only-files
        Start-DockerDesktop
        Invoke-Compose @('up', '-d')
        & $python -X utf8 (Join-Path $Repo 'tools\setup_windows.py') --root $env:TORSTACK_ROOT
        if ($LASTEXITCODE -ne 0) { throw 'O setup falhou (ver acima).' }
    }
    'logs' {
        if (Test-Path $LogFile) { Get-Content $LogFile -Tail 40 -Encoding UTF8 }
    }
    'install' { Install-Shortcuts }
}

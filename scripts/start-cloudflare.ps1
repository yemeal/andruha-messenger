[CmdletBinding()]
param(
    [ValidateSet('quic', 'http2')]
    [string]$Protocol = 'quic',

    [ValidatePattern('^https://[a-z0-9-]+\.trycloudflare\.com$')]
    [string]$ExistingTunnelUrl
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root 'services/frontend'
$origin = 'http://127.0.0.1:5173'
$runDirectory = Join-Path ([IO.Path]::GetTempPath()) 'andruha-cloudflare'
$tunnelLog = Join-Path $runDirectory 'cloudflared.log'
$tunnel = $null

function Get-HttpStatus([string]$Url) {
    curl.exe --silent --max-time 5 --output NUL --write-out '%{http_code}' $Url
}

function Wait-ForHttp([string]$Url, [string]$Expected, [int]$Attempts) {
    for ($attempt = 0; $attempt -lt $Attempts; $attempt++) {
        if ((Get-HttpStatus $Url) -eq $Expected) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Get-TunnelUrl {
    if (Test-Path -LiteralPath $tunnelLog) {
        $match = Select-String -LiteralPath $tunnelLog -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' |
            Select-Object -First 1
        if ($match) { return $match.Matches[0].Value }
    }
}

$previousEnvironment = @{}
foreach ($key in 'AUTH_COOKIE_SECURE', 'DEV_LOGS', 'WS_ALLOWED_ORIGINS') {
    $previousEnvironment[$key] = [Environment]::GetEnvironmentVariable($key)
}

Push-Location $root
try {
    New-Item -ItemType Directory -Force -Path $runDirectory | Out-Null
    if ((Get-HttpStatus "$origin/app") -ne '200') {
        Push-Location $frontend
        try {
            if (-not (Test-Path 'node_modules/vite/bin/vite.js')) {
                npm.cmd ci
                if ($LASTEXITCODE) { throw 'npm ci failed.' }
            }
            npm.cmd run build
            if ($LASTEXITCODE) { throw 'Frontend build failed.' }
        } finally {
            Pop-Location
        }
        $previewLog = Join-Path $runDirectory 'vite.log'
        Start-Process -FilePath (Get-Command node.exe).Source -WorkingDirectory $frontend `
            -ArgumentList 'node_modules/vite/bin/vite.js', 'preview', '--host', '127.0.0.1', '--port', '5173', '--strictPort' `
            -WindowStyle Hidden -RedirectStandardOutput $previewLog -RedirectStandardError "$previewLog.err"
        if (-not (Wait-ForHttp "$origin/app" '200' 10)) { throw "Frontend did not start. See $previewLog.err" }
    }

    $dockerVersion = docker info --format '{{.ServerVersion}}' 2>$null
    if (-not $dockerVersion -or $LASTEXITCODE) {
        docker desktop start
        if ($LASTEXITCODE) { throw 'Docker Desktop could not start.' }
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            $dockerVersion = docker info --format '{{.ServerVersion}}' 2>$null
            if ($dockerVersion -and -not $LASTEXITCODE) { break }
            Start-Sleep -Seconds 2
        }
        if (-not $dockerVersion -or $LASTEXITCODE) { throw 'Docker Engine is unavailable.' }
    }

    $url = $ExistingTunnelUrl
    if (-not $url) { $url = Get-TunnelUrl }
    $tunnelFailure = $null
    if (-not $url -or (Get-HttpStatus "$url/app") -ne '200') {
        $tunnel = Start-Process -FilePath (Get-Command cloudflared.exe).Source -PassThru `
            -ArgumentList 'tunnel', '--no-autoupdate', '--protocol', $Protocol, '--http-host-header', '127.0.0.1:5173', '--url', $origin `
            -WindowStyle Hidden -RedirectStandardError $tunnelLog -RedirectStandardOutput "$tunnelLog.out"
        $url = $null
        for ($attempt = 0; $attempt -lt 25; $attempt++) {
            $url = Get-TunnelUrl
            if ($url -or $tunnel.HasExited) { break }
            Start-Sleep -Seconds 1
        }
        if (-not $url) { $tunnelFailure = "Cloudflare did not issue a URL. See $tunnelLog" }
    }

    $env:AUTH_COOKIE_SECURE = 'true'
    $env:DEV_LOGS = 'false'
    if ($url) {
        $origins = @('http://localhost:5173', $origin, 'http://localhost:8080', 'http://127.0.0.1:8080', $url)
        $origins += $env:WS_ALLOWED_ORIGINS -split ',' | Where-Object { $_ }
        $env:WS_ALLOWED_ORIGINS = ($origins | Select-Object -Unique) -join ','
    }
    # Compose starts missing services and only recreates containers whose configuration changed.
    $composeArgs = @('compose')
    if (Test-Path -LiteralPath '.secrets/yandex-storage.env' -PathType Leaf) {
        $composeArgs += @('--env-file', '.env', '--env-file', '.secrets/yandex-storage.env',
            '-f', 'docker-compose.yml', '-f', 'docker-compose.yandex.yml')
    }
    docker @composeArgs up -d --wait --wait-timeout 240
    if ($LASTEXITCODE) { throw 'Docker Compose did not reach readiness.' }
    if ($tunnelFailure) { throw $tunnelFailure }
    if (-not (Wait-ForHttp "$url/app" '200' 6)) { throw "Public frontend did not respond. See $tunnelLog" }
    if (-not (Wait-ForHttp "$url/api/v1/auth/me" '401' 4)) { throw "Public API did not return the expected HTTP 401. URL: $url" }

    Write-Output "$url/app"
} catch {
    if ($tunnel -and -not $tunnel.HasExited) { Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue }
    throw
} finally {
    foreach ($key in $previousEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previousEnvironment[$key])
    }
    Pop-Location
}

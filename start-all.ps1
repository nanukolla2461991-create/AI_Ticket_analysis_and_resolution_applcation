<#
.SYNOPSIS
  Starts the backend and the frontend, each in its own window.
  Copies that are still running are stopped first, so every run is a fresh start.

.EXAMPLE
  .\start-all.ps1                 # local use: dev server on http://localhost:5173
  .\start-all.ps1 -Share          # build, serve on port 4173 and open a Cloudflare tunnel (a new link every time)
#>
param(
    [switch]$Share
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot

function Test-PortInUse([int]$Port) {
    [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Start-ServerWindow([string]$Title, [string]$Dir, [string]$Command) {
    $script = "`$Host.UI.RawUI.WindowTitle = '$Title'; Set-Location -LiteralPath '$Dir'; $Command"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
    Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded | Out-Null
}

function Wait-Url([string]$Name, [string]$Url, [int]$TimeoutSec = 90) {
    Write-Host "  Waiting for $Name ..." -NoNewline
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest $Url -UseBasicParsing -TimeoutSec 5 | Out-Null
            Write-Host " ready" -ForegroundColor Green
            return $true
        } catch {
            # A 401 still means the server is up.
            if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) {
                Write-Host " ready" -ForegroundColor Green
                return $true
            }
            Start-Sleep -Seconds 2
        }
    }
    Write-Host " not responding after $TimeoutSec s; check its window" -ForegroundColor Yellow
    return $false
}

function Start-Server([string]$Name, [int]$Port, [string]$Dir, [string]$Command, [string]$CheckUrl, [int]$TimeoutSec = 90) {
    Write-Host "$Name (port $Port)"
    if (Test-PortInUse $Port) {
        throw "Port $Port is still in use, so $Name cannot start."
    }
    if (-not (Test-Path -LiteralPath $Dir)) {
        Write-Host "  Folder not found: $Dir; skipped" -ForegroundColor Yellow
        return
    }
    Start-ServerWindow $Name $Dir $Command
    Wait-Url $Name $CheckUrl $TimeoutSec | Out-Null
}

# The newest quick-tunnel link in a cloudflared log. Links have hyphens; api.trycloudflare.com is not a link.
function Get-TunnelUrl([string]$Log) {
    if (-not $Log -or -not (Test-Path -LiteralPath $Log)) { return $null }
    $m = Select-String -LiteralPath $Log -Pattern "https://[a-z0-9]+(-[a-z0-9]+)+\.trycloudflare\.com" | Select-Object -Last 1
    if ($m) { $m.Matches[0].Value }
}

# Waits until a new link opens on this computer. A new address takes a while to become known, and a DNS server that is
# asked too early remembers "not found". So ask a public one first (for 30 s at most: some networks block it).
function Wait-PublicLink([string]$Url, [int]$TimeoutSec = 120) {
    $name = ([uri]$Url).Host
    $start = Get-Date
    while (((Get-Date) - $start).TotalSeconds -lt [Math]::Min(30, $TimeoutSec)) {
        try {
            Resolve-DnsName $name -Type A -Server 1.1.1.1 -DnsOnly -QuickTimeout -ErrorAction Stop | Out-Null
            break
        } catch { Start-Sleep -Seconds 2 }
    }
    while (((Get-Date) - $start).TotalSeconds -lt $TimeoutSec) {
        try {
            Invoke-WebRequest "$Url/api/health" -UseBasicParsing -TimeoutSec 10 | Out-Null
            return $true
        } catch {
            Start-Sleep -Seconds 4
            try { Clear-DnsClientCache -ErrorAction Stop } catch { }
        }
    }
    return $false
}

# The processes to stop for one server: the process itself, the ones that started it, and its window if this script
# opened it. Only python, node, cmd and cloudflared are followed, so an editor or your own terminal is never included.
function Get-ServerProcess([int]$Id, [string]$Dir, [hashtable]$All, [switch]$Known) {
    $own = @()
    for ($p = $All[$PID]; $p -and $own -notcontains $p.ProcessId; $p = $All[[int]$p.ParentProcessId]) { $own += $p.ProcessId }

    $chain = @()
    $found = @()
    $p = $All[$Id]
    while ($p -and $chain -notcontains $p) {
        if ($p.Name -eq "powershell.exe") {
            if ($p.CommandLine -match '-NoExit .*-EncodedCommand "?([A-Za-z0-9+/=]+)') {
                $script = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($Matches[1]))
                if ($script.StartsWith('$Host.UI.RawUI.WindowTitle = ') -and $script.Contains("-LiteralPath '$Dir'")) { $found = $chain + $p }
            }
            break
        }
        if ($p.Name -notmatch '^(python[\d.]*|node|cmd|cloudflared)\.exe$') { break }
        $chain += $p
        if ($Known -and $chain.Count -eq 1) { $found = $chain }
        if ("$($p.CommandLine) $($p.ExecutablePath)".IndexOf("$Dir\", [StringComparison]::OrdinalIgnoreCase) -ge 0) { $found = $chain }
        # Windows reuses process numbers, so a real parent must be older.
        $parent = $All[[int]$p.ParentProcessId]
        $p = if ($parent -and $parent.CreationDate -le $p.CreationDate) { $parent }
    }
    $found | Where-Object { $own -notcontains $_.ProcessId }
}

function Get-AllProcesses {
    $all = @{}
    Get-CimInstance Win32_Process | ForEach-Object { $all[[int]$_.ProcessId] = $_ }
    $all
}

function Stop-Found($Processes) {
    foreach ($p in $Processes) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Stop-Server([string]$Name, [int]$Port, [string]$Dir) {
    $ids = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    if (-not $ids) { return }
    $all = Get-AllProcesses
    foreach ($id in $ids) {
        $found = @(Get-ServerProcess $id $Dir $all)
        if (-not $found) {
            throw "Port $Port is used by another program: $($all[[int]$id].Name) (process $id). Close it, then run this again."
        }
        Write-Host "  $Name (port $Port)"
        Stop-Found $found
    }
    $deadline = (Get-Date).AddSeconds(10)
    while ((Test-PortInUse $Port) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
    if (Test-PortInUse $Port) { throw "Could not stop $Name on port $Port. Close its window, then run this again." }
}

# Stops the tunnels to port 4173, working or not. Other cloudflared tunnels are left alone.
function Stop-ShareTunnel {
    $all = Get-AllProcesses
    foreach ($p in @($all.Values | Where-Object { $_.Name -eq "cloudflared.exe" })) {
        if ($p.CommandLine -notmatch "--url[= ]+`"?https?://(localhost|127\.0\.0\.1):4173\b") { continue }
        Write-Host "  Cloudflare tunnel (process $($p.ProcessId)); its link stops working"
        Stop-Found (Get-ServerProcess $p.ProcessId $Root $all -Known)
        Wait-Process -Id $p.ProcessId -Timeout 10 -ErrorAction SilentlyContinue
        # Windows can list a process for a moment after it has ended, so being listed does not mean that it still runs.
        $left = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
        if ($left -and -not $left.HasExited) { throw "Could not stop the tunnel (process $($p.ProcessId)). Close its window, then run this again." }
    }
}

$backend = Join-Path $Root "Backend"
$frontend = Join-Path $Root "Frontend"

# 0. Stop what this run is going to start
Write-Host "Stopping what is still running"
if ($Share) {
    Stop-ShareTunnel
    Stop-Server "Frontend preview" 4173 $frontend
} else {
    Stop-Server "Frontend" 5173 $frontend
}
Stop-Server "Backend" 8000 $backend

# 1. Backend. .venv314 is the Python 3.14 environment that semantic SOP search needs; use it when it exists.
$venv = if (Test-Path -LiteralPath (Join-Path $backend ".venv314\Scripts\python.exe")) { ".venv314" } else { ".venv" }
Start-Server "Backend" 8000 $backend `
    ".\$venv\Scripts\python -m uvicorn app.main:app --port 8000" `
    "http://127.0.0.1:8000/api/health" 120

# 2. Frontend
if (-not $Share) {
    Start-Server "Frontend" 5173 $frontend 'npm run dev' "http://localhost:5173/"
    Write-Host ""
    Write-Host "Open http://localhost:5173" -ForegroundColor Cyan
    return
}

Write-Host "Frontend build"
Push-Location $frontend
try {
    npm run build | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
} finally {
    Pop-Location
}
Start-Server "Frontend preview" 4173 $frontend 'npm run preview' "http://localhost:4173/"

# 3. Cloudflare tunnel
Write-Host "Cloudflare tunnel"
$cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $cloudflared) { $cloudflared = Join-Path $env:USERPROFILE "cloudflared\cloudflared.exe" }
if (-not (Test-Path -LiteralPath $cloudflared)) {
    Write-Host "  cloudflared not found. See 'Sharing with a password' in README.md." -ForegroundColor Yellow
    return
}

$log = Join-Path $env:TEMP "ticket-reader-tunnel.log"
Remove-Item -LiteralPath $log -ErrorAction SilentlyContinue
Start-ServerWindow "Cloudflare tunnel" $Root "& '$cloudflared' tunnel --url http://localhost:4173 --logfile '$log'"

Write-Host "  Waiting for the link ..." -NoNewline
$url = $null
$deadline = (Get-Date).AddSeconds(60)
while (-not $url -and (Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 2
    $url = Get-TunnelUrl $log
}
if ($url) {
    Write-Host " created" -ForegroundColor Green
    Write-Host "  Waiting until the link opens (up to 2 minutes) ..." -NoNewline
    if (Wait-PublicLink $url) {
        Write-Host " ready" -ForegroundColor Green
    } else {
        Write-Host " not yet" -ForegroundColor Yellow
        Write-Host "  The link does not open on this computer yet. Try it again in a few minutes, or on a phone." -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "Share this link with the password from Backend\.env:" -ForegroundColor Cyan
    Write-Host "  $url" -ForegroundColor Cyan
} else {
    Write-Host " no link after 60 s; check the tunnel window" -ForegroundColor Yellow
}

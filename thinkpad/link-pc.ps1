# Turns on big mode with your main PC. On the ThinkPad:
#   powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\wispr\link-pc.ps1" -PC <the PC's address>
# It lets that PC (and nothing else) report in on port 8090 (admin prompt), updates config.toml and restarts Wispr.
param([Parameter(Mandatory = $true)][string]$PC)
$ErrorActionPreference = 'Stop'
$W = Join-Path $env:USERPROFILE 'wispr'
$ip = $null
try { $ip = ([System.Net.Dns]::GetHostAddresses($PC) | Where-Object AddressFamily -eq 'InterNetwork' | Select-Object -First 1).IPAddressToString } catch {}
if (-not $ip) { throw "Can't find $PC. Use the PC's IPv4 address." }
$rule = "Remove-NetFirewallRule -DisplayName 'Wispr coordinator' -ErrorAction SilentlyContinue; " +
        "New-NetFirewallRule -DisplayName 'Wispr coordinator' -Direction Inbound -Action Allow -Protocol TCP " +
        "-LocalPort 8090 -RemoteAddress $ip -Profile Any | Out-Null"
Write-Host "Letting $ip report in: click Yes on the admin prompt"
Start-Process powershell.exe -Verb RunAs -Wait -ArgumentList "-NoProfile -Command $rule"
& py "$W\coordinator\control.py" link "$W\config.toml" $ip
if ($LASTEXITCODE -ne 0) { throw "couldn't update config.toml" }
$me = (Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | Select-Object -First 1).IPv4Address.IPAddress
Write-Host ""
Write-Host "This ThinkPad's address: $me   <- you need it on the PC" -ForegroundColor Yellow
Read-Host "Write it down, then press Enter to restart Wispr"
& powershell -ExecutionPolicy Bypass -File "$W\update.ps1" -Restart

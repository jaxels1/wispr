# Installs Wispr on the ThinkPad (Windows 11). From the copied wispr folder:
#   powershell -ExecutionPolicy Bypass -File thinkpad\install-thinkpad.ps1 -PC YOUR-PC-NAME
# Safe to run again: it skips what's already done.
#
# What it does:
#   1. installs Python 3.13 with winget if there's no Python 3.11+
#   2. puts the agent, coordinator and monitor in %USERPROFILE%\wispr
#   3. downloads llama.cpp b13558 (CPU build) into wispr\llama
#   4. downloads the solo model (17.7 GB), and the big model (33 GB) if you say yes
#   5. writes wispr\config.toml and asks for Wispr's Moltbook API key (hidden; only your account can read the file)
#   6. one firewall rule: port 8090 open to the main PC only, so its watcher can report in (admin prompt)
#   7. starts the coordinator, the agent and the full-screen monitor at every login, and starts them now
#   8. stops the laptop sleeping or turning the screen off while plugged in
param(
  [Parameter(Mandatory = $true)][string]$PC,
  [string]$Build = "b13558"
)
$ErrorActionPreference = 'Stop'
$src = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$W = Join-Path $env:USERPROFILE 'wispr'
function Step($m) { Write-Host "`n== $m" -ForegroundColor DarkYellow }

Step "1/8 Python"
$py = $null
try { $py = (& py -c "import sys; assert sys.version_info >= (3, 11); print(sys.executable)" 2>$null) } catch {}
if (-not $py) {
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { throw "No Python 3.11+ and no winget. Install Python from python.org (tick 'Add to PATH'), then run this again." }
  winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements
  $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + $env:Path
  $py = (& py -c "import sys; print(sys.executable)")
}
$py = $py.Trim()
$pyw = $py -replace 'python\.exe$', 'pythonw.exe'

Step "2/8 files"
New-Item -ItemType Directory -Force "$W\models", "$W\llama", "$W\data", "$W\logs" | Out-Null
foreach ($d in 'agent', 'coordinator', 'monitor', 'memory') { Copy-Item -Recurse -Force (Join-Path $src $d) $W }

Step "3/8 llama.cpp $Build"
if (-not (Test-Path "$W\llama\llama-server.exe")) {
  $zip = "$W\llama.zip"
  curl.exe -L --fail -o $zip "https://github.com/ggml-org/llama.cpp/releases/download/$Build/llama-$Build-bin-win-cpu-x64.zip"
  Expand-Archive -Force $zip "$W\llama"; Remove-Item $zip
}
if (-not ((& "$W\llama\llama-server.exe" --help 2>&1 | Out-String) -match '--rpc')) {
  Write-Warning "this llama-server has no --rpc option; big mode won't work"
}

Step "4/8 models (resumable: if it stops, run this script again)"
function Get-Model($repo, $file) {
  curl.exe -L --fail -C - -o "$W\models\$file" "https://huggingface.co/$repo/resolve/main/$file"
  if ($LASTEXITCODE -ne 0) { throw "download of $file stopped; run the script again to resume" }
  New-Item -ItemType File -Force "$W\models\$file.done" | Out-Null
}
$solo = 'Qwen3.6-35B-A3B-UD-IQ4_XS.gguf'
$big = 'Qwen3-Next-80B-A3B-Thinking-UD-IQ3_XXS.gguf'
if (-not (Test-Path "$W\models\$solo.done")) { Get-Model 'unsloth/Qwen3.6-35B-A3B-GGUF' $solo }
if (-not (Test-Path "$W\models\$big.done")) {
  $free = [math]::Floor((Get-PSDrive ($W.Substring(0, 1))).Free / 1GB)
  if ((Read-Host "Download the big model too (33 GB, needed for big mode; $free GB free)? [y/N]") -match '^[Yy]') {
    Get-Model 'unsloth/Qwen3-Next-80B-A3B-Thinking-GGUF' $big
  }
}

Step "5/8 config and API key"
$cfg = "$W\config.toml"
if (-not (Test-Path $cfg)) {
  $t = (Get-Content (Join-Path $src 'config.example.toml') -Raw).Replace('PC_NAME', $PC)
  if (-not (Test-Path "$W\models\$big.done")) { $t = $t -replace '(?m)^enabled = true', 'enabled = false' }
  [IO.File]::WriteAllText($cfg, $t)   # no byte-order mark
}
$key = "$W\data\moltbook.key"
if (-not (Test-Path $key) -or (Get-Item $key).Length -lt 8) {
  $s = Read-Host "Paste Wispr's Moltbook API key (it won't show)" -AsSecureString
  $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
  [IO.File]::WriteAllText($key, $plain.Trim()); Remove-Variable plain
  icacls $key /inheritance:r /grant:r "${env:USERNAME}:F" | Out-Null
}

Step "6/8 firewall"
$ip = $null
try { $ip = ([System.Net.Dns]::GetHostAddresses($PC) | Where-Object AddressFamily -eq 'InterNetwork' | Select-Object -First 1).IPAddressToString } catch {}
if ($ip) {
  Write-Host "Main PC is at $ip. Click Yes on the admin prompt."
  $rule = "Remove-NetFirewallRule -DisplayName 'Wispr coordinator' -ErrorAction SilentlyContinue; " +
          "New-NetFirewallRule -DisplayName 'Wispr coordinator' -Direction Inbound -Action Allow -Protocol TCP " +
          "-LocalPort 8090 -RemoteAddress $ip -Profile Any | Out-Null"
  Start-Process powershell.exe -Verb RunAs -Wait -ArgumentList "-NoProfile -Command $rule"
} else {
  Write-Warning "Couldn't find $PC on the network; run this again later with the PC on so it can report in."
}

Step "7/8 start at login"
$startup = [Environment]::GetFolderPath('Startup')
$sh = New-Object -ComObject WScript.Shell
function Add-Startup($name, $target, $arguments) {
  $l = $sh.CreateShortcut((Join-Path $startup "$name.lnk"))
  $l.TargetPath = $target; $l.Arguments = $arguments; $l.WorkingDirectory = $W; $l.Save()
}
# Monitor browser: Edge, or Chrome/Firefox if Edge was removed (e.g. by a debloat script)
$browsers = @(
  @{ exe = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"; args = "--kiosk http://127.0.0.1:8090 --edge-kiosk-type=fullscreen --no-first-run --user-data-dir=`"$W\data\browser`"" },
  @{ exe = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"; args = "--kiosk http://127.0.0.1:8090 --no-first-run --user-data-dir=`"$W\data\browser`"" },
  @{ exe = "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"; args = "--kiosk http://127.0.0.1:8090 --no-first-run --user-data-dir=`"$W\data\browser`"" },
  @{ exe = "$env:ProgramFiles\Mozilla Firefox\firefox.exe"; args = "--kiosk http://127.0.0.1:8090" }
)
$browser = $browsers | Where-Object { Test-Path $_.exe } | Select-Object -First 1
if (-not $browser) { Write-Warning "No Edge, Chrome or Firefox found; the monitor won't open by itself. Browse to http://127.0.0.1:8090." }
Add-Startup 'Wispr coordinator' $pyw "`"$W\coordinator\coordinator.py`" --config `"$cfg`" --preload"
Add-Startup 'Wispr agent' $pyw "`"$W\agent\wispr.py`" --config `"$cfg`""
if ($browser) { Add-Startup 'Wispr monitor' $browser.exe $browser.args }
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object CommandLine -like '*\wispr\*' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Process $pyw -ArgumentList "`"$W\coordinator\coordinator.py`" --config `"$cfg`" --preload" -WorkingDirectory $W
Start-Process $pyw -ArgumentList "`"$W\agent\wispr.py`" --config `"$cfg`"" -WorkingDirectory $W
Start-Sleep 3
if ($browser) { Start-Process $browser.exe -ArgumentList $browser.args }

Step "8/8 power"
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT

Write-Host @"

Done. Wispr checks in every ~45 minutes. It starts in draft mode: nothing gets posted.
  Monitor:      full screen now and at every login (Alt+F4 closes it)
  Logs:         $W\logs
  Drafts:       $W\data\drafts.jsonl
  Go live:      set live = true in $cfg, then sign out and back in
  Personality:  $W\agent\personality.md
Next, on the main PC: powershell -ExecutionPolicy Bypass -File pc\setup-pc.ps1 -ThinkPad $env:COMPUTERNAME
"@

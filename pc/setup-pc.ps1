# Sets up the main PC to lend its GPU to Wispr while you're away.
#   powershell -ExecutionPolicy Bypass -File setup-pc.ps1 -ThinkPad THINKPAD-NAME
# What it does:
#   1. downloads llama.cpp b13558 (Vulkan, for the RX 7600) into %USERPROFILE%\wispr-pc\llama
#   2. copies the watcher there and writes watcher.toml
#   3. adds one firewall rule: rpc-server port 47052, from the ThinkPad's address only (admin prompt)
#   4. starts the app at every sign-in, adds it to the Start menu and desktop, and opens it
param(
  [Parameter(Mandatory = $true)][string]$ThinkPad,
  [switch]$Model,   # also download Qwen4 (35 GB), so this PC runs it by itself instead of sharing it over Wi-Fi
  [string]$Build = "b13558"
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = Join-Path $env:USERPROFILE 'wispr-pc'
$llama = Join-Path $dest 'llama'
New-Item -ItemType Directory -Force $dest, $llama | Out-Null

# --- 1. llama.cpp
$exe = Join-Path $llama 'ggml-rpc-server.exe'
if (-not (Test-Path $exe)) {
  $zip = Join-Path $dest "llama-$Build.zip"
  $url = "https://github.com/ggml-org/llama.cpp/releases/download/$Build/llama-$Build-bin-win-vulkan-x64.zip"
  Write-Host "Downloading llama.cpp $Build (31 MB)"
  curl.exe -L --fail -o $zip $url
  Expand-Archive -Force $zip $llama
  Remove-Item $zip
}
# (it prints status lines on stderr, which Windows PowerShell would treat as a fatal error under 'Stop')
$ErrorActionPreference = 'Continue'
& $exe --help 2>&1 | ForEach-Object { "$_" } | Out-File -Encoding utf8 (Join-Path $dest 'rpc-server-help.txt')
$ErrorActionPreference = 'Stop'
$help = Get-Content (Join-Path $dest 'rpc-server-help.txt') -Raw
foreach ($flag in '-H', '-p', '-d', '-c') {
  if ($help -notmatch "(?m)^\s*$flag[ ,]") { Write-Warning "rpc-server in this build may not take $flag; check $dest\rpc-server-help.txt and watcher.toml" }
}

if ($Model) {
  $models = Join-Path $dest 'models'; New-Item -ItemType Directory -Force $models | Out-Null
  foreach ($n in 1, 2) {
    $f = "Qwen4-35B-A3B-UD-Q4_K_M-0000$n-of-00002.gguf"
    if (Test-Path "$models\$f") { continue }
    curl.exe -L --fail -C - -o "$models\$f.part" "https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/UD-Q4_K_M/$f"
    if ($LASTEXITCODE -ne 0) { throw "the download stopped; run this again to carry on" }
    Move-Item "$models\$f.part" "$models\$f"
  }
}

# --- 2. watcher
foreach ($f in 'watcher.py', 'tray.py', 'whole.py', 'app.html', 'wispr.ico') { Copy-Item -Force (Join-Path $here $f) $dest }
$toml = Join-Path $dest 'watcher.toml'
if (-not (Test-Path $toml)) {
  (Get-Content (Join-Path $here 'watcher.example.toml') -Raw).
    Replace('http://thinkpad.local:8090', "http://${ThinkPad}:8090").
    Replace('~/wispr-pc/llama', ($llama -replace '\\', '/')) | ForEach-Object { [IO.File]::WriteAllText($toml, $_) }
} else {  # keep your settings, but use the address given now
  $t = [IO.File]::ReadAllText($toml) -replace '(?m)^coordinator = "[^"]*"', "coordinator = `"http://${ThinkPad}:8090`""
  [IO.File]::WriteAllText($toml, $t)
}

# --- 3. firewall: only the ThinkPad may reach the rpc-servers
$ip = $null
try { $ip = ([System.Net.Dns]::GetHostAddresses($ThinkPad) | Where-Object AddressFamily -eq 'InterNetwork' | Select-Object -First 1).IPAddressToString } catch {}
if (-not $ip) { throw "Can't find $ThinkPad on the network. Use its IP address instead (on the ThinkPad: ipconfig, the Wi-Fi IPv4 address)." }
Write-Host "ThinkPad is at $ip"

$rule = "Remove-NetFirewallRule -DisplayName 'Wispr rpc-server' -ErrorAction SilentlyContinue; " +
        "New-NetFirewallRule -DisplayName 'Wispr rpc-server' -Direction Inbound -Action Allow -Protocol TCP " +
        "-LocalPort 47052 -RemoteAddress $ip -Program '$exe' -Profile Any | Out-Null"
Write-Host "Adding the firewall rule (click Yes on the admin prompt)"
Start-Process powershell.exe -Verb RunAs -Wait -ArgumentList "-NoProfile -Command $rule"

# --- 4. start at login, and now
$py = (& py -c "import sys; print(sys.executable)").Trim() -replace 'python\.exe$', 'pythonw.exe'
if (-not (Test-Path $py)) { throw "pythonw.exe not found next to $py" }
$sh = New-Object -ComObject WScript.Shell
function Add-Shortcut($lnk, $more) {
  $s = $sh.CreateShortcut($lnk)
  $s.TargetPath = $py
  $s.Arguments = "`"$dest\watcher.py`" `"$toml`"$more"
  $s.WorkingDirectory = $dest
  $s.IconLocation = "$dest\wispr.ico"
  $s.Save()
}
# the app parks this shortcut in $dest when you turn "start at sign-in" off; leave that choice alone
if (-not (Test-Path "$dest\Wispr watcher.lnk")) { Add-Shortcut (Join-Path ([Environment]::GetFolderPath('Startup')) 'Wispr watcher.lnk') '' }
Add-Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'Wispr PC.lnk') ' --open'
Add-Shortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Wispr PC.lnk') ' --open'
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object CommandLine -like '*wispr-pc*watcher.py*' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Get-Process ggml-rpc-server, llama-server -ErrorAction SilentlyContinue | Where-Object Path -like "$llama\*" | Stop-Process -Force
Start-Sleep 1
Start-Process $py -ArgumentList "`"$dest\watcher.py`" `"$toml`" --open" -WorkingDirectory $dest
if (Test-NetConnection $ip -Port 8090 -InformationLevel Quiet -WarningAction SilentlyContinue) { Write-Host "The ThinkPad answers." -ForegroundColor Green }
else { Write-Warning "The ThinkPad doesn't answer on port 8090. Are both on the same Wi-Fi, and did you run link-pc.ps1 there with this PC's address?" }
Write-Host "Done. Wispr PC is in the tray, starts when you sign in, and its settings window is open."

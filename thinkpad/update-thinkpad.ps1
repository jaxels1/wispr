# Updates Wispr on the ThinkPad: new code in, your config, API key, drafts and notes untouched.
#   From the stick:  powershell -ExecutionPolicy Bypass -File D:\wispr\thinkpad\update-thinkpad.ps1
#   From GitHub:     the "Update Wispr" shortcut on the desktop (or add -FromGitHub)
#   Restart only:    -Restart (what the monitor's Restart button runs)
param([switch]$FromGitHub, [switch]$Force, [switch]$Restart, [string]$Repo = 'jaxels1/wispr', [string]$Branch = 'main',
      [string]$Source, [string]$Version, [string]$Temp, [switch]$Detached)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # no progress bars: they break hidden runs and slow Expand-Archive
$W = Join-Path $env:USERPROFILE 'wispr'
if (-not (Test-Path "$W\config.toml")) { throw "Wispr isn't installed here yet; run install-thinkpad.ps1 instead." }

# Outside tools (curl, py, powershell) print progress and warnings on stderr. When this runs hidden from the
# monitor, Windows PowerShell turns any stderr line into a fatal error, so they always run through here:
# their stderr lands in the log as plain text and only the exit code decides.
function Invoke-Tool {
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & $args[0] @($args | Select-Object -Skip 1) 2>&1 | ForEach-Object { "$_" } }
  finally { $ErrorActionPreference = $old }
}
function Say([string]$t) { try { Write-Host $t } catch { } }   # never let a closed log stop the update
$c = "$W\config.toml"
$edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"

function Stop-Wispr {
  Say "Stopping Wispr"
  Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object CommandLine -like '*\wispr\*' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Get-Process llama-server -ErrorAction SilentlyContinue | Where-Object Path -like "$W\*" | Stop-Process -Force
  Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -like '*127.0.0.1:8090*' -or $_.CommandLine -like '*wispr\data\browser*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Start-Wispr {
  Say "Starting Wispr"
  $pyw = ((Invoke-Tool py -c "import sys; print(sys.executable)") | Select-Object -Last 1).Trim() -replace 'python\.exe$', 'pythonw.exe'
  Start-Process $pyw -ArgumentList "`"$W\coordinator\coordinator.py`" --config `"$c`" --preload" -WorkingDirectory $W
  Start-Process $pyw -ArgumentList "`"$W\agent\wispr.py`" --config `"$c`"" -WorkingDirectory $W
  if (Test-Path "$W\memvenv\Scripts\pythonw.exe") { Start-Process "$W\memvenv\Scripts\pythonw.exe" -ArgumentList "`"$W\memory\memsvc.py`" --config `"$c`"" -WorkingDirectory $W }
  Start-Sleep 3
  if (Test-Path $edge) { Start-Process $edge -ArgumentList "--kiosk http://127.0.0.1:8090 --edge-kiosk-type=fullscreen --no-first-run --user-data-dir=`"$W\data\browser`"" }
}

if ($Restart) { Stop-Wispr; Start-Wispr; Say "Done."; return }

$src = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path "$src\agent\wispr.py") -or -not (Test-Path "$src\thinkpad")) { $FromGitHub = $true }

# (PowerShell names ignore case: $version below IS the -Version parameter, so don't blank it when handed over)
$tmp = $null
if ($Source) { $src = $Source; $tmp = $Temp; $FromGitHub = $false }  # handed over from an older updater
else { $version = $null }
if ($FromGitHub) {
  Say "Checking GitHub ($Repo)"
  $sha = (Invoke-Tool curl.exe -fsSL -H "Accept: application/vnd.github.sha" "https://api.github.com/repos/$Repo/commits/${Branch}?nocache=$([DateTime]::UtcNow.Ticks)" -H "Cache-Control: no-cache")
  if ($LASTEXITCODE -ne 0 -or -not $sha) { throw "Couldn't reach GitHub. Is the ThinkPad online?" }
  $sha = ($sha | Out-String).Trim()
  $version = $sha.Substring(0, 7)
  $have = if (Test-Path "$W\data\version.txt") { (Get-Content "$W\data\version.txt" -Raw).Trim() } else { '' }
  $memOk = Test-Path "$W\models\memory\Phi-3.5-mini-instruct-int4-cw-ov\.done"
  $vkOk = Test-Path "$W\llama-vulkan\llama-server.exe"
  if ($have -eq $version -and $memOk -and $vkOk -and -not $Force) { Say "Already up to date ($version)."; Start-Sleep 3; return }
  $tmp = Join-Path $env:TEMP ("wispr-update-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
  New-Item -ItemType Directory $tmp | Out-Null
  Invoke-Tool curl.exe -fsSL -o "$tmp\wispr.zip" "https://codeload.github.com/$Repo/zip/$sha"
  if ($LASTEXITCODE -ne 0) { throw "Download failed." }
  Expand-Archive "$tmp\wispr.zip" "$tmp\x"
  $src = (Get-ChildItem "$tmp\x" -Directory | Select-Object -First 1).FullName
  if (-not (Test-Path "$src\agent\wispr.py")) { throw "The download doesn't look like Wispr; nothing changed." }
  Say "  new version $version (you had $(if ($have) { $have } else { 'an older copy' }))"
  # let the new version's own updater do the rest, so new steps run on the first try
  if ([Console]::IsOutputRedirected) {   # hidden (from the monitor): the new updater detaches itself
    Invoke-Tool powershell -ExecutionPolicy Bypass -File "$src\thinkpad\update-thinkpad.ps1" -Source $src -Version $version -Temp $tmp
  } else {                               # in a window: run it right here so you can watch
    & powershell -ExecutionPolicy Bypass -File "$src\thinkpad\update-thinkpad.ps1" -Source $src -Version $version -Temp $tmp
  }
  return
}

# Started hidden from the monitor (output piped to a log)? Carry on in a process of our own, so nothing the
# caller does (or its log closing) can stop this halfway with Wispr shut down.
if (-not $Detached -and [Console]::IsOutputRedirected) {
  New-Item -ItemType Directory -Force "$W\logs" | Out-Null
  $a = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"", '-Detached')
  if ($Source) { $a += @('-Source', "`"$Source`"", '-Version', "`"$Version`"", '-Temp', "`"$Temp`"") }
  if ($Force) { $a += '-Force' }
  Start-Process powershell -ArgumentList $a -WindowStyle Hidden `
    -RedirectStandardOutput "$W\logs\update-run.log" -RedirectStandardError "$W\logs\update-run.err.log"
  Say "Updating in the background; the monitor comes back when it's done (log: update-run)."
  return
}

Stop-Wispr
try {

Say "Copying the new version"
foreach ($d in 'agent', 'coordinator', 'monitor', 'memory') {
  $keep = if ($d -eq 'agent' -and (Test-Path "$W\agent\personality.md")) { [IO.File]::ReadAllText("$W\agent\personality.md") } else { $null }
  $edited = $keep -and (Test-Path "$W\data\personality.default.md") -and $keep -ne [IO.File]::ReadAllText("$W\data\personality.default.md")
  Copy-Item -Recurse -Force (Join-Path $src $d) $W
  if ($edited) {
    # you edited the personality: keep yours, save the new default next to it
    Copy-Item "$src\agent\personality.md" "$W\agent\personality.new.md" -Force
    [IO.File]::WriteAllText("$W\agent\personality.md", $keep)
    Say "  kept your edited personality.md; the new default is in personality.new.md"
  }
}
New-Item -ItemType Directory -Force "$W\data" | Out-Null
Copy-Item "$src\agent\personality.md" "$W\data\personality.default.md" -Force
Get-ChildItem $W -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

# keep a copy of this script and a desktop shortcut, so next time is one double-click
Copy-Item "$src\thinkpad\update-thinkpad.ps1" "$W\update.ps1" -Force
Copy-Item "$src\thinkpad\link-pc.ps1" "$W\link-pc.ps1" -Force
if (Test-Path "$src\thinkpad\setup-memory.ps1") { Copy-Item "$src\thinkpad\setup-memory.ps1" "$W\setup-memory.ps1" -Force }
$desk = [Environment]::GetFolderPath('Desktop')
$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desk 'Update Wispr.lnk'))
$s.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$s.Arguments = "-ExecutionPolicy Bypass -File `"$W\update.ps1`" -FromGitHub"
$s.WorkingDirectory = $W; $s.Save()
if (Test-Path $edge) {  # reopens the monitor after its Close button
  $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desk 'Wispr.lnk'))
  $s.TargetPath = $edge
  $s.Arguments = "--kiosk http://127.0.0.1:8090 --edge-kiosk-type=fullscreen --no-first-run --user-data-dir=`"$W\data\browser`""
  $s.WorkingDirectory = $W; $s.Save()
}
if ($version) { [IO.File]::WriteAllText("$W\data\version.txt", $version) }
if ($tmp) { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }

# memory on the NPU: set it up the first time (one-time ~2 GB download)
if (-not (Test-Path "$W\models\memory\Phi-3.5-mini-instruct-int4-cw-ov\.done") -and (Test-Path "$src\thinkpad\setup-memory.ps1")) {
  try { & "$src\thinkpad\setup-memory.ps1" } catch { Say "Memory setup didn't finish: $($_.Exception.Message). Wispr works without it; run Update Wispr again to retry." }
}

# the iGPU engine: the same llama.cpp version, Vulkan build (one-time download). Settings > Model picks the engine.
$Build = 'b13558'
if (-not (Test-Path "$W\llama-vulkan\llama-server.exe")) {
  Say "Downloading the iGPU (Vulkan) build of llama.cpp $Build"
  try {
    $z = Join-Path $env:TEMP "llama-vulkan-$Build.zip"
    Invoke-Tool curl.exe -fsSL -o $z "https://github.com/ggml-org/llama.cpp/releases/download/$Build/llama-$Build-bin-win-vulkan-x64.zip"
    if ($LASTEXITCODE -ne 0) { throw "download failed" }
    $vk = "$W\llama-vulkan"
    if (Test-Path $vk) { Remove-Item -Recurse -Force $vk }
    Expand-Archive -Force $z $vk; Remove-Item $z
    $exe = Get-ChildItem $vk -Recurse -Filter llama-server.exe | Select-Object -First 1
    if (-not $exe) { throw "no llama-server.exe in the download" }
    if ($exe.DirectoryName -ne $vk) { Get-ChildItem $exe.DirectoryName | Move-Item -Destination $vk -Force }  # some zips have a folder inside
    Say "  done; pick it in Settings > Model > Engine, or press Benchmark there first"
  } catch { Say "  couldn't get it ($($_.Exception.Message)). Wispr keeps using the CPU; Update Wispr tries again." }
}

# config.toml written by older installers may start with a byte-order mark; strip it
[IO.File]::WriteAllText($c, [IO.File]::ReadAllText($c))
} catch {
  Say "Update step failed: $($_.Exception.Message)"
  Say "Starting the version that's there; press Update again to retry."
} finally {
  Start-Wispr   # whatever happened above, Wispr comes back
}
Say "Done."

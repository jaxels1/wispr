# One-time setup for Wispr's memory on the NPU: OpenVINO in its own Python environment plus two
# small models (about 2.1 GB). The updater runs this by itself the first time; safe to run again.
$ErrorActionPreference = 'Continue'  # tools print progress to stderr; exit codes are checked below
$W = Join-Path $env:USERPROFILE 'wispr'
$V = "$W\memvenv"
$M = "$W\models\memory"

Write-Host "== Memory: Python environment"
if (-not (Test-Path "$V\Scripts\python.exe")) { & py -m venv $V }
& "$V\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade openvino-genai huggingface_hub
if ($LASTEXITCODE -ne 0) { throw "Installing OpenVINO failed." }
$dev = & "$V\Scripts\python.exe" -c "import openvino as ov; print(' '.join(ov.Core().available_devices))"
Write-Host "  OpenVINO sees: $dev"
if ($dev -notmatch 'NPU') { Write-Host "  No NPU visible (driver missing?). Memory will run on the Intel graphics or CPU instead." -ForegroundColor Yellow }

Write-Host "== Memory: models"
New-Item -ItemType Directory -Force $M | Out-Null
foreach ($r in 'bge-base-en-v1.5-int8-ov', 'Phi-3.5-mini-instruct-int4-cw-ov') {
  if (Test-Path "$M\$r\.done") { Write-Host "  $r already here"; continue }
  Write-Host "  downloading $r"
  & "$V\Scripts\hf.exe" download "OpenVINO/$r" --local-dir "$M\$r"
  if ($LASTEXITCODE -ne 0) { throw "Downloading $r failed; run this again to resume." }
  New-Item -ItemType File "$M\$r\.done" | Out-Null
}

Write-Host "== Memory: config"
$c = "$W\config.toml"; $t = [IO.File]::ReadAllText($c)
if ($t -notmatch '(?m)^\[memory\]') {
  $t = $t.TrimEnd() + "`r`n`r`n[memory]                   # notes kept by a small model on the NPU`r`nurl = `"http://127.0.0.1:8091`"`r`nport = 8091`r`ndevice = `"NPU`"            # falls back to GPU, then CPU`r`nembed_model = `"~/wispr/models/memory/bge-base-en-v1.5-int8-ov`"`r`nllm_model = `"~/wispr/models/memory/Phi-3.5-mini-instruct-int4-cw-ov`"`r`ndb = `"~/wispr/data/memory.db`"`r`n"
  [IO.File]::WriteAllText($c, $t)
}

Write-Host "== Memory: start with Windows"
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Wispr memory.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = "$V\Scripts\pythonw.exe"
$s.Arguments = "`"$W\memory\memsvc.py`" --config `"$c`""
$s.WorkingDirectory = $W; $s.Save()
if (-not (Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object CommandLine -like '*memsvc*')) {
  Start-Process "$V\Scripts\pythonw.exe" -ArgumentList "`"$W\memory\memsvc.py`" --config `"$c`"" -WorkingDirectory $W
}
Write-Host "Memory is set up and starting. The first start compiles the models for the NPU, which can take a few minutes."

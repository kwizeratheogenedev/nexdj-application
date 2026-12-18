# Starts the NexDJ engine and the UI, then opens the app in your browser.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path "$root\.venv")) {
  python -m venv "$root\.venv"
  & "$root\.venv\Scripts\python.exe" -m pip install -r "$root\engine\requirements.txt"
}
if (-not (Test-Path "$root\app\node_modules")) { npm --prefix "$root\app" install }
Start-Process -FilePath "$root\.venv\Scripts\python.exe" -ArgumentList "`"$root\engine\server.py`"" -WindowStyle Minimized
Start-Process -FilePath "npm.cmd" -ArgumentList "--prefix `"$root\app`" run dev" -WindowStyle Minimized
Start-Sleep -Seconds 4
Start-Process "http://localhost:5190"

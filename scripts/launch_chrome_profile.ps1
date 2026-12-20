param(
    [Parameter(Mandatory)][string]$ProfileDir,
    [Parameter(Mandatory)][ValidateRange(1,65535)][int]$Port
)
$ErrorActionPreference = 'Stop'
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") |
    Where-Object {Test-Path -LiteralPath $_} | Select-Object -First 1
if (!$chrome) { throw 'Chrome not found' }
$dir = [IO.Path]::GetFullPath($ProfileDir)
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Start-Process -FilePath $chrome -WindowStyle Normal -ArgumentList @(
    '--remote-debugging-address=127.0.0.1', "--remote-debugging-port=$Port",
    ('--user-data-dir="' + $dir + '"'), '--no-first-run', '--no-default-browser-check',
    '--disable-background-timer-throttling', '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding'
)

# Relaunch Brave on the real profile with the DevTools protocol exposed.
#
# The extension bridge relays through chrome.debugger and its injected helpers
# are broken as shipped, so the reliable path is to talk to Brave directly.
# The profile is untouched: same cookies, same logins, same tabs.
$ErrorActionPreference = 'Stop'

$port = if ($args[0]) { [int]$args[0] } else { 9333 }
$brave = 'C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe'

$windows = Get-Process brave -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 }
foreach ($w in $windows) {
    $null = $w.CloseMainWindow()
    Write-Output "close requested: pid=$($w.Id)"
}
Start-Sleep -Seconds 8

$left = Get-Process brave -ErrorAction SilentlyContinue
if ($left) {
    Write-Output "still running ($($left.Count) procs) - forcing"
    Stop-Process -Name brave -Force
    Start-Sleep -Seconds 4
} else {
    Write-Output "brave exited cleanly"
}

Write-Output "relaunching with --remote-debugging-port=$port"
Start-Process $brave -ArgumentList "--remote-debugging-port=$port"

for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 2
    try {
        $version = (Invoke-WebRequest "http://127.0.0.1:$port/json/version" -UseBasicParsing -TimeoutSec 3).Content | ConvertFrom-Json
        Write-Output "cdp ready: $($version.Browser)"
        $targets = (Invoke-WebRequest "http://127.0.0.1:$port/json/list" -UseBasicParsing -TimeoutSec 3).Content | ConvertFrom-Json
        $pages = $targets | Where-Object { $_.type -eq 'page' }
        Write-Output "page targets: $($pages.Count)"
        foreach ($p in $pages) { Write-Output "  $($p.id.Substring(0,8))  $($p.url)" }
        break
    } catch {
        if ($i -eq 29) { Write-Output "cdp never came up: $($_.Exception.Message)" }
    }
}

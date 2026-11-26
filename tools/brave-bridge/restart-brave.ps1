# Restart Brave so the unpacked extension reloads background.js from disk.
# Chrome caches extension resources until the extension is reloaded, and the
# only reliable reload for an unpacked build is a browser restart.
$ErrorActionPreference = 'Stop'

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

Write-Output "relaunching"
Start-Process "C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
Start-Sleep -Seconds 25

Write-Output "waiting for the extension to reconnect"
for ($i = 0; $i -lt 12; $i++) {
    try {
        $status = (Invoke-WebRequest "http://127.0.0.1:4517/status" -UseBasicParsing -TimeoutSec 4).Content
        $parsed = $status | ConvertFrom-Json
        if ($parsed.connected) {
            Write-Output "connected since $($parsed.since)"
            break
        }
    } catch {
        Write-Output "status probe failed: $($_.Exception.Message)"
    }
    Start-Sleep -Seconds 5
}

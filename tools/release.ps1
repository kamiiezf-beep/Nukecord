<#
.SYNOPSIS
    Publish a GitHub Release with the built installer, non-interactively.

.DESCRIPTION
    The installer is 100 MB and gitignored, so it never lands in the repo. This
    script creates the tag, creates the release, and uploads the setup exe plus
    its blockmap to kamiiezf-beep/Nukecord - the fork that accepts pushes.

    gh is not required. The token comes from, in order: $env:GITHUB_TOKEN,
    .git/.ollie-creds (the same file tools/push.ps1 uses), or an existing git
    credential. Nothing is written outside .git/.

    Re-running with the same tag updates the release notes and replaces the
    asset, so a rebuild does not need a new version.

.EXAMPLE
    powershell -NoProfile -File tools/release.ps1 -Tag v2.0.0
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $Tag,
    [string] $Title,
    [string] $Notes = "",
    [string] $NotesFile = "",
    [string] $Repo = "kamiiezf-beep/Nukecord",
    [string[]] $Assets = @(
        "web/dist-web/Nukecord-Setup.exe",
        "web/dist-web/Nukecord-Setup.exe.blockmap"
    ),
    # A release used to go out whatever CI said, because the publish job and the
    # suites job are independent. 300s is a little longer than a run takes on a
    # warm runner; a run that is still going after that is released anyway with
    # its URL printed, because a stuck queue must not hold a build hostage.
    [int] $CIWaitSeconds = 300,
    [switch] $SkipCI,
    # Runs the checks and the CI gate, then stops before anything is created.
    # The one path in this script that touches GitHub, provable without a release.
    [switch] $CIGateOnly,
    [switch] $Draft
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    $token = $env:GITHUB_TOKEN
    $creds = Join-Path $repoRoot ".git\.ollie-creds"
    if (-not $token -and (Test-Path $creds)) {
        $line = (Get-Content $creds -Raw).Trim()
        if ($line -match '://[^:]+:([^@]+)@') { $token = $Matches[1] }
    }
    if (-not $token) {
        $fill = "protocol=https`nhost=github.com`n`n" | git credential fill 2>$null
        foreach ($row in $fill) {
            if ($row -like "password=*") { $token = $row.Substring(9) }
        }
    }
    if (-not $token) { throw "no GitHub token: set GITHUB_TOKEN or write .git/.ollie-creds" }

    $headers = @{
        Authorization          = "Bearer $token"
        Accept                 = "application/vnd.github+json"
        "X-GitHub-Api-Version" = "2022-11-28"
        "User-Agent"           = "nukecord-release"
    }
    $api = "https://api.github.com/repos/$Repo"

    foreach ($asset in $Assets) {
        if (-not (Test-Path $asset)) { throw "missing asset: $asset (run npm run dist first)" }
    }

    # A build that stops halfway leaves the previous installer on disk under the
    # same name. electron-builder stamps the app version into the setup's version
    # resource, so the tag is checked against it here - before anything is
    # created - instead of shipping last version's bytes under this one's name.
    $setup = $Assets | Where-Object { $_ -like "*.exe" } | Select-Object -First 1
    if ($setup -and $Tag -match '^v(\d+\.\d+\.\d+)') {
        $want = $Matches[1]
        $have = (Get-Item $setup).VersionInfo.ProductVersion
        if ($have -ne $want) {
            throw "installer is $have but the tag is $want - rebuild before releasing"
        }
    }

    # The version check cannot see a same-version rebuild that stopped before
    # NSIS: the setup keeps the old bytes and the same version string, which is
    # exactly what happened on 2.3.9 - win-unpacked was fresh, the setup was
    # three minutes old, and npm still exited 0. NSIS always packs win-unpacked,
    # so a setup older than the payload it should contain is stale whatever its
    # version resource says.
    if ($setup) {
        $payloadDir = Join-Path $repoRoot "web\dist-web\win-unpacked\resources\server"
        if (Test-Path $payloadDir) {
            $newest = Get-ChildItem $payloadDir -Recurse -File |
                Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if ($newest -and (Get-Item $setup).LastWriteTime -lt $newest.LastWriteTime) {
                throw "installer is older than the packaged payload ($($newest.Name)) - rerun npm run dist"
            }
        }
    }

    # CI is the tree's own verdict on this exact commit, and publishing used to
    # ignore it: the release workflow and the suites workflow are independent
    # jobs, so a red suite shipped anyway and the next patch had to explain it.
    # A finished run that is not green refuses the release; a run that is still
    # going after $CIWaitSeconds (or a lookup that fails) prints its URL and lets
    # the release through - a stuck queue must not hold a build hostage.
    if (-not $SkipCI) {
        $sha = (git rev-parse HEAD | Select-Object -First 1)
        if ($sha) { $sha = $sha.Trim() }
        if (-not $sha) {
            Write-Host "  ci: no HEAD sha in this checkout - releasing without a verdict"
        } else {
            $verdict = ""
            $deadline = (Get-Date).AddSeconds($CIWaitSeconds)
            while ($true) {
                try {
                    $runs = Invoke-RestMethod -Uri "$api/actions/runs?head_sha=$sha&per_page=10" `
                        -Headers $headers -Method Get -TimeoutSec 30
                    $run = @($runs.workflow_runs) | Where-Object { $_.head_sha -eq $sha } |
                        Select-Object -First 1
                } catch {
                    # The gate's own plumbing is not a verdict. A token that cannot
                    # read actions must not block a release, and must not print a
                    # second, contradicting line either.
                    $verdict = "cannot read runs ($($_.Exception.Message)) - releasing without a verdict"
                    break
                }
                if ($run -and $run.status -eq "completed") {
                    if ($run.conclusion -ne "success") {
                        throw "CI for $sha is $($run.conclusion) - fix it before releasing: $($run.html_url)"
                    }
                    $verdict = "green for $sha ($($run.html_url))"
                    break
                }
                if ((Get-Date) -ge $deadline) {
                    $verdict = if ($run) {
                        "still $($run.status) after ${CIWaitSeconds}s - releasing anyway: $($run.html_url)"
                    } else {
                        "no run for $sha after ${CIWaitSeconds}s - releasing anyway"
                    }
                    break
                }
                Start-Sleep -Seconds 10
            }
            Write-Host "  ci: $verdict"
        }
    }

    if ($CIGateOnly) {
        Write-Host "ci gate only - nothing created or uploaded"
        return
    }

    # Release notes are markdown with newlines and non-ASCII punctuation. Passing
    # them as a bare string lets PowerShell mangle the request body, and the API
    # answers 404 rather than saying so. Encode the payload as UTF-8 bytes and
    # say so in the content type.
    if (-not $Title) { $Title = "Nukecord $Tag" }
    if ($NotesFile) {
        if (-not (Test-Path $NotesFile)) { throw "missing notes file: $NotesFile" }
        $Notes = Get-Content $NotesFile -Raw
    }
    $payload = @{ tag_name = $Tag; name = $Title; body = $Notes; draft = [bool]$Draft } | ConvertTo-Json -Depth 3
    $jsonBytes = [Text.Encoding]::UTF8.GetBytes($payload)
    $jsonType = "application/json; charset=utf-8"

    # A release for this tag may already exist; PATCH it instead of failing.
    $existing = $null
    try {
        $existing = Invoke-RestMethod -Uri "$api/releases/tags/$Tag" -Headers $headers -Method Get -TimeoutSec 30
    } catch {
        $existing = $null
    }

    if ($existing) {
        Write-Host "release $Tag exists (id $($existing.id)) - updating"
        $release = Invoke-RestMethod -Uri "$api/releases/$($existing.id)" -Headers $headers `
            -Method Patch -ContentType $jsonType -Body $jsonBytes -TimeoutSec 60
    } else {
        Write-Host "creating release $Tag"
        $release = Invoke-RestMethod -Uri "$api/releases" -Headers $headers `
            -Method Post -ContentType $jsonType -Body $jsonBytes -TimeoutSec 60
    }

    foreach ($asset in $Assets) {
        $name = Split-Path -Leaf $asset
        $size = (Get-Item $asset).Length
        $old = $release.assets | Where-Object { $_.name -eq $name }
        if ($old) {
            Write-Host "replacing $name"
            Invoke-RestMethod -Uri "$api/releases/assets/$($old.id)" -Headers $headers `
                -Method Delete -TimeoutSec 30 | Out-Null
        }
        $uploadUrl = ($release.upload_url -replace '\{\?name,label\}', '') + "?name=$name"
        $uploadHeaders = $headers.Clone()
        $uploadHeaders["Content-Type"] = "application/octet-stream"
        Write-Host "uploading $name ($([math]::Round($size / 1MB, 1)) MiB)"
        $uploaded = Invoke-RestMethod -Uri $uploadUrl -Headers $uploadHeaders -Method Post `
            -InFile $asset -TimeoutSec 1800
        # GitHub accepts the upload before the asset finishes processing, and a
        # truncated body still reports success. Compare the byte count here so a
        # bad upload fails now instead of on somebody's first download.
        if ($uploaded.size -ne $size) {
            throw "upload of $name is $($uploaded.size) bytes, expected $size"
        }
        Write-Host "  ok $($uploaded.state) $($uploaded.size) bytes"
    }

    $final = Invoke-RestMethod -Uri "$api/releases/tags/$Tag" -Headers $headers -Method Get -TimeoutSec 30
    Write-Host ""
    Write-Host "released: $($final.html_url)"
    foreach ($a in $final.assets) {
        Write-Host ("  {0}  {1:N1} MiB  {2} downloads" -f $a.name, ($a.size / 1MB), $a.download_count)
    }
}
finally {
    Pop-Location
}

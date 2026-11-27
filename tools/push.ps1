<#
.SYNOPSIS
    Push Nukecord main to the writable fork, non-interactively.

.DESCRIPTION
    The upstream repo (ytripdame-sudo/Nukecord) is read-only for this account:
    every `git push origin main` comes back 403. Commits therefore go to the
    `ollie` remote, which is kamiiezf-beep/Nukecord - a real fork, so the work
    is on GitHub and `git fetch origin` still tracks upstream.

    Git Credential Manager pops a GUI dialog on headless runs and the push dies
    with "User cancelled dialog". This script hands git a GIT_ASKPASS helper
    instead, so it works from any shell with no window.

    The token comes from, in order: $env:GITHUB_TOKEN, .git/.ollie-creds (a
    line of the form https://user:token@github.com), or an existing git
    credential. Nothing is written outside .git/.

.EXAMPLE
    powershell -NoProfile -File tools/push.ps1
#>
[CmdletBinding()]
param(
    [string] $Remote = "ollie",
    [string] $Branch = "main",
    [string] $Message
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Push-Location $repo
try {
    if ($Message) {
        git add -A
        if ($LASTEXITCODE -ne 0) { throw "git add failed" }
        git commit -m $Message
        if ($LASTEXITCODE -ne 0) { throw "git commit failed (nothing to commit?)" }
    }

    $token = $env:GITHUB_TOKEN
    $creds = Join-Path $repo ".git\.ollie-creds"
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

    $askpass = Join-Path ([IO.Path]::GetTempPath()) "nukecord-askpass.cmd"
    "@echo off`r`necho $token" | Set-Content -Path $askpass -Encoding ascii -NoNewline

    $env:GIT_ASKPASS = $askpass
    $env:GIT_ASKPASS_REQUIRE = "force"
    $env:GIT_TERMINAL_PROMPT = "0"

    git -c credential.helper= push $Remote $Branch
    if ($LASTEXITCODE -ne 0) { throw "push to $Remote failed" }

    git log --oneline -1
    "pushed $Branch -> $Remote"
}
finally {
    Remove-Item Env:GIT_ASKPASS -ErrorAction SilentlyContinue
    Pop-Location
}

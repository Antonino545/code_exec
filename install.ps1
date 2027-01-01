$ErrorActionPreference = "Stop"

Write-Host "=== code-exec Windows Installer ===" -ForegroundColor Cyan

# 1. Verify Python
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    $pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
}

if (-not $pythonCmd) {
    Write-Error "Python 3 is not found in your PATH. Please install Python 3.9+ from https://python.org"
    exit 1
}

# 2. Target installation directory
$repoUrl = "https://github.com/Antonino545/code_exec.git"

# The command gets its own copy, so editing a checkout cannot break it. -Dev runs the checkout itself.
if ($args -contains "-Dev") {
    $installDir = $PSScriptRoot
    if (-not $installDir -or -not (Test-Path (Join-Path $installDir "code_exec.py"))) {
        Write-Error "-Dev must be run from a code_exec checkout: .\install.ps1 -Dev"
        exit 1
    }
    Write-Host "Development install: code-exec runs directly from $installDir" -ForegroundColor Yellow
} else {
    $installDir = Join-Path $env:LOCALAPPDATA "code-exec"
    if (Test-Path (Join-Path $installDir ".git")) {
        Write-Host "Updating repository in $installDir..." -ForegroundColor Yellow
        # main can be force-pushed, so fall back to a reset when the copy has no edits.
        git -C $installDir fetch origin main
        if ($LASTEXITCODE -eq 0) {
            git -C $installDir merge --ff-only FETCH_HEAD
            if ($LASTEXITCODE -ne 0 -and -not (git -C $installDir status --porcelain --untracked-files=no)) {
                git -C $installDir reset --keep FETCH_HEAD
            }
        }
    } else {
        Write-Host "Cloning code-exec repository to $installDir..." -ForegroundColor Cyan
        git clone --depth=1 $repoUrl $installDir
    }
}

# 3. Create runner wrapper in a persistent User PATH bin folder
$binDir = Join-Path $env:LOCALAPPDATA "Programs\code-exec\bin"
if (-not (Test-Path $binDir)) {
    New-Item -ItemType Directory -Path $binDir -Force | Out-Null
}

$pyExe = if ($pythonCmd -and $pythonCmd.Source) { $pythonCmd.Source } else { "python" }
$cmdScript = @"
@echo off
"$pyExe" "$installDir\code_exec.py" %*
"@

$cmdPath = Join-Path $binDir "code-exec.cmd"
Set-Content -Path $cmdPath -Value $cmdScript -Encoding ASCII

Write-Host "Created executable wrapper at $cmdPath" -ForegroundColor Green

# 4. Check & add to User PATH persistently
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$pathList = $userPath -split ';' | Where-Object { $_ -ne "" }

if ($pathList -notcontains $binDir) {
    $newPath = ($pathList + $binDir) -join ';'
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    $env:Path = "$env:Path;$binDir"
    Write-Host "✓ Added $binDir to persistent User PATH." -ForegroundColor Green
    Write-Host "  The current session has been updated automatically." -ForegroundColor Green
} else {
    Write-Host "✓ $binDir is already present in User PATH." -ForegroundColor Green
}

Write-Host "`nInstallation successful! Restart PowerShell or run: code-exec --help" -ForegroundColor Cyan

# 5. Offer the guided setup page (extension, start at login, token)
if ([Environment]::UserInteractive) {
    $answer = Read-Host "Open the setup page for the browser extension? [Y/n]"
    if ($answer -eq "" -or $answer -match "^[yY]") {
        & $pyExe (Join-Path $installDir "code_exec.py") setup
    }
}

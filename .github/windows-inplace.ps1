#Requires -Version 7.2
# Run with pwsh after npm run dist, on a disposable Windows runner only.
# Exercise the installer itself, outside the checkout and its parent node_modules.
param([Parameter(Mandatory)][ValidateSet('Reproduce','Repair')][string]$Phase)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or $env:GITHUB_ACTIONS -ne 'true' -or
    $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_ARCH -ne 'X64') {
    throw 'This test requires a fresh GitHub-hosted Windows x64 runner.'
}

function Invoke-Program([string]$File, [string]$Options, [int]$TimeoutSeconds) {
    $start = [Diagnostics.ProcessStartInfo]::new($File, $Options)
    $start.UseShellExecute = $false
    $start.WorkingDirectory = $scratch
    $start.Environment['TEMP'] = $scratch
    $start.Environment['TMP'] = $scratch
    $process = [Diagnostics.Process]::Start($start)
    try {
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            $process.Kill($true)
            throw "$File did not exit after $TimeoutSeconds seconds."
        }
        if ($process.ExitCode -ne 0) { throw "$File exited with code $($process.ExitCode)." }
    } finally {
        $process.Dispose()
    }
}

function Test-Desktop([string]$Phase, [string]$ExpectedVersion, [int]$TimeoutSeconds = 180) {
    Write-Host "Checking installed nanoMuse $ExpectedVersion ($Phase)"
    $log = Join-Path $profileDir 'desktop.log'
    $image = Join-Path $scratch "$Phase.png"
    if (Test-Path -LiteralPath $log) { Move-Item -LiteralPath $log -Destination "$image.previous.log" }
    # --screenshot loads the Host in the real window, skips update checks and quits.
    try {
        Invoke-Program "$install\nanomuse-desktop.exe" "--user-data-dir=$scratch\electron --screenshot=$image" $TimeoutSeconds
    } catch {
        if (Test-Path -LiteralPath $log) {
            Get-Content -LiteralPath $log -Tail 40 |
                Select-String ' (install:|runtime:|start failed:|host exited:|startup:|dsh! Error|ready:|screenshot:)' |
                ForEach-Object { Write-Host ($_.Line -replace 'https?://\S+', '[URL]' -replace 'token=\S+', 'token=...') }
        }
        throw
    }
    $messages = Get-Content -Raw -LiteralPath $log
    if (-not $messages.Contains("nanoMuse Desktop $ExpectedVersion starting (win32 x64, packaged=true)") -or
        -not $messages.Contains("NANOMUSE_PY=$runtime") -or $messages -notmatch 'ready: http://127\.0\.0\.1:' -or
        $messages -match 'ERR_MODULE_NOT_FOUND|start failed:|runtime: no bundled runtime') {
        throw "The installed app did not start with its Host and runtime ($Phase)."
    }
    $bytes = [IO.File]::ReadAllBytes($image)
    if ($bytes.Length -lt 1000 -or [BitConverter]::ToString($bytes, 0, 8) -ne '89-50-4E-47-0D-0A-1A-0A') {
        throw "The window did not produce a PNG ($Phase)."
    }
    if ((Get-FileHash -LiteralPath $sentinel).Hash -ne $original) { throw "Profile changed ($Phase)." }
    Write-Host "Installed window, Host, bundled runtime path and saved profile verified ($Phase)."
}

$scratch = Join-Path ([IO.Path]::GetPathRoot($env:LOCALAPPDATA)) "nm-$env:GITHUB_RUN_ID"
$install = Join-Path $scratch '桌面 测试\nanomuse-desktop'
$profileDir = Join-Path $scratch '测试 用户\.nanomuse\desktop'
$sentinel = Join-Path $profileDir 'profiles\nanomuse\cordis.patch.yml'
$runtime = Join-Path $install 'resources\runtime\nanomuse.exe'
$shell = Join-Path $install 'resources\app.asar'
$log = Join-Path $profileDir 'desktop.log'
$uninstaller = Join-Path $install 'Uninstall nanomuse-desktop.exe'
$name = 'nanoMuse-Desktop-1.0.12-win-x64.exe'
$env:NANOMUSE_DESKTOP_HOME = $profileDir
$env:NANOMUSE_PY = $null
$env:NODE_PATH = $null
$env:ELECTRON_RUN_AS_NODE = $null

if ($Phase -eq 'Reproduce') {
    if (Test-Path -LiteralPath $scratch) { throw 'The temporary path already exists.' }
    New-Item -ItemType Directory -Path (Split-Path $sentinel) -Force | Out-Null
    Set-Content -LiteralPath $sentinel -Value "# Keep this profile $([guid]::NewGuid())`n[]"
    $original = (Get-FileHash -LiteralPath $sentinel).Hash
    Set-Content -LiteralPath "$scratch\profile.sha256" -Value $original
    $before = Join-Path $scratch $name
    curl.exe -fsSL --retry 3 --max-time 300 -o $before "https://github.com/nano-muse/nanoMuse/releases/download/v1.0.12/$name"
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $before).Hash -ne
        '452a830f364a3372a5061289ce738f4aacba28249a086b6f27bb49fe15dc9961') { throw 'Wrong published installer.' }
    Invoke-Program $before "/currentuser /S /D=$install" 600
    Test-Desktop 'published' '1.0.12'
    Set-Content -LiteralPath "$scratch\before.sha256" -Value (Get-FileHash -LiteralPath $shell).Hash
    Move-Item -LiteralPath $uninstaller -Destination "$scratch\previous-uninstaller.exe"
    Move-Item -LiteralPath $log -Destination "$scratch\baseline.log"
    $start = [Diagnostics.ProcessStartInfo]::new("$install\nanomuse-desktop.exe", "--user-data-dir=$scratch\electron --screenshot=$scratch\old.png")
    $start.UseShellExecute = $false
    $start.WorkingDirectory = $scratch
    $process = [Diagnostics.Process]::Start($start)
    try {
        $reproduced = $false
        for ($n = 0; $n -lt 170 -and -not $process.HasExited; $n++) {
            if (Test-Path -LiteralPath $log) {
                $messages = Get-Content -Raw -LiteralPath $log
                if ($messages -match 'ready: http://127\.0\.0\.1:') { throw 'Published build started unexpectedly.' }
                if ($messages -match 'install: waiting for the Windows installer to finish' -and
                    $messages -match 'install: missing or empty Uninstall nanomuse-desktop\.exe' -and
                    $messages -match 'start failed:') { $reproduced = $true; break }
            }
            Start-Sleep -Seconds 1
        }
        if (-not $reproduced) { throw 'The published failure did not reproduce.' }
        Write-Host 'Confirmed the published 1.0.12 startup failure after moving the uninstaller.'
    } finally {
        if (-not $process.HasExited) { $process.Kill($true); $process.WaitForExit(10000) | Out-Null }
        $process.Dispose()
    }
    return
}

$original = Get-Content -LiteralPath "$scratch\profile.sha256"
$beforeHash = Get-Content -LiteralPath "$scratch\before.sha256"
if (Test-Path -LiteralPath $uninstaller) { throw 'Uninstaller was not absent before upgrade.' }
$candidate = (Get-Item -LiteralPath "candidate\$name").FullName
Write-Host "Installer SHA256: $((Get-FileHash -LiteralPath $candidate).Hash)"
Invoke-Program $candidate "/currentuser /S /D=$install" 600
if ((Get-FileHash -LiteralPath $shell).Hash -eq $beforeHash) { throw 'Setup left the old shell in place.' }
if ((Get-Item -LiteralPath $uninstaller).Length -eq 0) { throw 'Setup did not restore the uninstaller.' }
if (Test-Path -LiteralPath "$install\.nanomuse-installing") { throw 'Verification did not finish.' }
Test-Desktop 'in-place-repair' '1.0.12' -TimeoutSeconds 90
Move-Item -LiteralPath $uninstaller -Destination "$scratch\candidate-uninstaller.exe"
Test-Desktop 'without-uninstaller' '1.0.12' -TimeoutSeconds 90
if (Select-String -LiteralPath $log -Pattern 'install: waiting for the Windows installer') {
    throw 'The verified app unnecessarily waited for Windows setup.'
}
Write-Host 'Verified same-version in-place repair, profile preservation and startup without the uninstaller.'

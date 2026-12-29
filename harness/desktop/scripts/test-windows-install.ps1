#Requires -Version 7.2
# Run with pwsh after npm run dist, on a disposable Windows runner only.
# Exercise the installer itself, outside the checkout and its parent node_modules.
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or $env:GITHUB_ACTIONS -ne 'true' -or
    $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_ARCH -ne 'X64') {
    throw 'This test requires a fresh GitHub-hosted Windows x64 runner.'
}

$desktop = Split-Path $PSScriptRoot
$repo = Split-Path (Split-Path $desktop)
$version = (Get-Content -Raw -LiteralPath "$desktop\package.json" | ConvertFrom-Json).version
$candidate = (Get-Item -LiteralPath "$desktop\dist\nanoMuse-Desktop-$version-win-x64.exe").FullName
$install = Join-Path $env:ProgramFiles 'nanomuse-desktop'
if (Test-Path -LiteralPath $install) { throw 'Refusing to replace an existing installation.' }

# The updater and NSIS both use temporary files. Keep them on the installation
# volume, even when the runner's checkout and RUNNER_TEMP live on a second disk.
$scratch = Join-Path ([IO.Path]::GetPathRoot($install)) "nm-install-$([guid]::NewGuid().ToString('N'))"
$profileDir = Join-Path $scratch '测试 用户\desktop'
$pending = Join-Path $install '.nanomuse-installing'
$resources = Join-Path $install 'resources'
$yaml = Join-Path $resources 'dsh\node_modules\js-yaml'
$runtime = Join-Path $resources 'runtime\nanomuse.exe'
$sentinel = Join-Path $profileDir 'profiles\nanomuse\cordis.patch.yml'
New-Item -ItemType Directory -Path (Split-Path $sentinel) -Force | Out-Null
Set-Content -LiteralPath $sentinel -Value "# Keep this profile $([guid]::NewGuid())`n[]"
$original = (Get-FileHash -LiteralPath $sentinel).Hash
$env:NANOMUSE_DESKTOP_HOME = $profileDir
$env:NANOMUSE_PY = $null
$env:NODE_PATH = $null
$env:ELECTRON_RUN_AS_NODE = $null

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

function Test-Candidate([string]$Phase) {
    if (Test-Path -LiteralPath $pending) { throw "Setup left its copy marker behind ($Phase)." }
    foreach ($relative in 'app.asar', 'dsh\node_modules\js-yaml\package.json', 'runtime\nanomuse.exe') {
        $staged = Get-FileHash -LiteralPath "$desktop\dist\win-unpacked\resources\$relative"
        if ((Get-FileHash -LiteralPath "$resources\$relative").Hash -ne $staged.Hash) {
            throw "Installed $relative differs from the build ($Phase)."
        }
    }
    node "$PSScriptRoot\smoke.mjs" --app $install
    if ($LASTEXITCODE -ne 0) { throw "Installed Host failed ($Phase)." }
    python "$repo\scripts\desktop-app\build-runtime.py" --check-only --target "$resources\runtime"
    if ($LASTEXITCODE -ne 0) { throw "Installed runtime failed ($Phase)." }
    Test-Desktop $Phase $version
}

$previous = Join-Path $scratch 'nanoMuse-Desktop-1.0.11-win-x64.exe'
$url = 'https://github.com/nano-muse/nanoMuse/releases/download/v1.0.11/nanoMuse-Desktop-1.0.11-win-x64.exe'
curl.exe -fsSL --retry 3 --max-time 300 --output $previous $url
if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $previous).Hash -ne
    'd8a2277236c35c56a0e017577e38511988fc49bad9eb15c8a8722eb97470b086') {
    throw 'Could not verify the official 1.0.11 installer.'
}
# NSIS requires /D last and unquoted, including for paths containing spaces.
Invoke-Program $previous "/allusers /S /D=$install" 600
Test-Desktop 'baseline' '1.0.11'

# Use the existing registration, like the updater. Start the GUI explicitly
# instead of --force-run so that the test owns its profile and lifetime.
$installer = Join-Path $scratch (Split-Path -Leaf $candidate)
Copy-Item -LiteralPath $candidate -Destination $installer
Invoke-Program $installer '--updated /S' 600
Test-Candidate 'update'

Move-Item -LiteralPath $yaml -Destination "$scratch\missing-js-yaml"
Move-Item -LiteralPath $runtime -Destination "$scratch\missing-nanomuse.exe"
Invoke-Program $installer '/S' 600
Test-Candidate 'repair'

# A verified installation must open without waiting two minutes for the
# uninstaller. Leave it absent for a real same-version repair as well.
$uninstaller = Join-Path $install 'Uninstall nanomuse-desktop.exe'
$saved = Join-Path $scratch 'saved-uninstaller.exe'
if ((Get-Item -LiteralPath $uninstaller).Length -eq 0) { throw 'The installed uninstaller is empty.' }
Move-Item -LiteralPath $uninstaller -Destination $saved
try {
    Test-Desktop 'missing-uninstaller' $version -TimeoutSeconds 90
    if (Test-Path -LiteralPath $uninstaller) { throw 'The uninstaller reappeared before repair.' }
    # An interrupted copy can leave a marker even when setup cannot run
    # the old uninstaller. A new verified copy must clear it.
    New-Item -ItemType Directory -Path $pending | Out-Null
    Invoke-Program $installer '/S' 600
    if ((Get-FileHash -LiteralPath $uninstaller).Hash -ne (Get-FileHash -LiteralPath $saved).Hash) {
        throw 'The installer did not restore its uninstaller.'
    }
    Remove-Item -LiteralPath $saved
    Test-Candidate 'repair-without-uninstaller'
} finally {
    if (Test-Path -LiteralPath $saved) {
        Move-Item -LiteralPath $saved -Destination $uninstaller -Force
    }
}

# Run the packaged EXE in disposable folders, without modifying a user's catalog.
param(
    [Parameter(Mandatory)][string] $Executable,
    [switch] $Baseline
)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $Executable).Path
$temporary = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
$work = Join-Path $temporary ("fontstudio-" + [guid]::NewGuid())
$fonts = Join-Path $work "גופנים לבדיקה"
$sub = Join-Path $fonts "תיקיית משנה"
$exe = Join-Path $work "FontStudio.exe"
$library = Join-Path $work "FontLibrary"
$database = Join-Path $work "FontStudioData/fontstudio.sqlite3"
New-Item -ItemType Directory -Path $sub -Force | Out-Null
Copy-Item -LiteralPath $source -Destination $exe
Write-Host ("SHA256 " + (Get-FileHash -Algorithm SHA256 -LiteralPath $exe).Hash)

# Verify the updater metadata extracted from the actual frozen executable.
$metadataPath = Join-Path $work "updater-metadata.json"
$probe = Start-Process -FilePath $exe -ArgumentList @("--updater-diagnostics", $metadataPath) -Wait -PassThru
if ($probe.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $metadataPath)) {
    throw "Packaged updater metadata probe failed (exit $($probe.ExitCode))."
}
$metadata = Get-Content -LiteralPath $metadataPath -Raw | ConvertFrom-Json
if ([int]$metadata.build -ne [int]$env:GITHUB_RUN_NUMBER) {
    throw "Packaged build mismatch: expected $env:GITHUB_RUN_NUMBER, got $($metadata.build)."
}
if ($metadata.channel -ne $env:FONTSTUDIO_UPDATE_CHANNEL) {
    throw "Packaged channel mismatch: expected $env:FONTSTUDIO_UPDATE_CHANNEL, got $($metadata.channel)."
}
Write-Host "UPDATER METADATA verified build=$($metadata.build) channel=$($metadata.channel)"
$first = Join-Path $env:WINDIR 'Fonts/arial.ttf'
$second = Join-Path $env:WINDIR 'Fonts/arialbd.ttf'
Copy-Item -LiteralPath $first -Destination (Join-Path $fonts 'גופן רגיל.ttf')
Copy-Item -LiteralPath $second -Destination (Join-Path $sub 'מודגש.TTF')
$script:launcher = $null

# Check the packaged window independently of Qt, including its non-client borders.
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class StudioWindowBounds {
    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    private struct MonitorInfo { public int Size; public Rect Monitor, Work; public uint Flags; }
    [DllImport("user32.dll")]
    private static extern IntPtr MonitorFromWindow(IntPtr window, uint flags);
    [DllImport("user32.dll")]
    private static extern bool GetMonitorInfoW(IntPtr monitor, ref MonitorInfo info);
    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(IntPtr window, out Rect frame);
    public static string Verify(IntPtr window) {
        MonitorInfo info = new MonitorInfo { Size = Marshal.SizeOf(typeof(MonitorInfo)) };
        Rect frame;
        if (!GetMonitorInfoW(MonitorFromWindow(window, 2), ref info) || !GetWindowRect(window, out frame))
            throw new Exception("Could not inspect the application work area");
        Rect work = info.Work;
        string bounds = String.Format("frame=({0},{1})-({2},{3}) work=({4},{5})-({6},{7})",
            frame.Left, frame.Top, frame.Right, frame.Bottom, work.Left, work.Top, work.Right, work.Bottom);
        if (frame.Left < work.Left || frame.Top < work.Top || frame.Right > work.Right ||
            frame.Bottom > work.Bottom || frame.Left >= frame.Right || frame.Top >= frame.Bottom)
            throw new Exception("Window exceeds work area: " + bounds);
        return bounds;
    }
}
'@

function Start-StudioCheck([string]$folder) {
    $options = @{FilePath=$exe; WorkingDirectory=$work; PassThru=$true}
    if ($folder) { $options.ArgumentList = '"' + $folder + '"' }
    $script:launcher = Start-Process @options
    $limit = [datetime]::UtcNow.AddSeconds(60)
    do {
        Start-Sleep -Milliseconds 100
        if ($script:launcher.HasExited) { throw "Exited at startup: $($script:launcher.ExitCode)" }
        $ui = Get-Process -Name FontStudio -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq $exe -and $_.MainWindowTitle.StartsWith('Font Studio') } |
            Select-Object -First 1
        if ($ui -and $ui.Responding) {
            if (-not $Baseline) {
                $bounds = [StudioWindowBounds]::Verify($ui.MainWindowHandle)
                Write-Host "WINDOW scale=$env:QT_SCALE_FACTOR $bounds"
            }
            return $ui
        }
    } while ([datetime]::UtcNow -lt $limit)
    throw 'No responsive main window'
}

function Close-StudioCheck($window, [string]$scenario) {
    $window.Refresh()
    $timer = [Diagnostics.Stopwatch]::StartNew()
    if (-not $window.CloseMainWindow()) { throw "Window rejected close: $scenario" }
    if (-not $window.WaitForExit(30000)) { throw "UI process did not exit: $scenario" }
    $childMs = $timer.ElapsedMilliseconds
    if (-not $script:launcher.WaitForExit(30000)) { throw "Launcher did not exit: $scenario" }
    $totalMs = $timer.ElapsedMilliseconds
    Write-Host "CLOSE $scenario child_ms=$childMs total_ms=$totalMs exit=$($script:launcher.ExitCode)"
    if ($script:launcher.ExitCode -ne 0) { throw 'Nonzero exit' }
    if (-not $Baseline -and $totalMs -gt 5000) { throw "Slow shutdown: $scenario" }
}

try {
    if (-not $Baseline) {
        $window = Start-StudioCheck $fonts
        $limit = [datetime]::UtcNow.AddSeconds(20)
        do {
            Start-Sleep -Milliseconds 100
            $window.Refresh()
            if ($window.HasExited) { throw "Preview window exited" }
        } until ($window.MainWindowTitle.EndsWith('קובצי גופן) · תצוגה ללא העתקה') -or [datetime]::UtcNow -gt $limit)
        Write-Host "PREVIEW title=$($window.MainWindowTitle)"
        if ($env:GITHUB_RUN_NUMBER -and -not $window.MainWindowTitle.StartsWith("Font Studio · בנייה $env:GITHUB_RUN_NUMBER —")) { throw 'Incorrect EXE build number' }
        if (-not $window.MainWindowTitle.EndsWith('גופנים לבדיקה (2 קובצי גופן) · תצוגה ללא העתקה')) { throw 'Missing preview faces' }
        if ((Get-ChildItem -LiteralPath $library -File).Count) { throw 'Preview copied files' }
        # Activate the focused import button using the keyboard in the actual Windows application.
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class StudioKeyboard {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern bool PostMessage(IntPtr hwnd, uint msg, IntPtr key, IntPtr param);
}
'@
        $hwnd = $window.MainWindowHandle
        [void][StudioKeyboard]::PostMessage($hwnd,0x100,0x20,0x00390001)
        Start-Sleep -Milliseconds 80
        [void][StudioKeyboard]::PostMessage($hwnd,0x101,0x20,0xC0390001)
        $limit = [datetime]::UtcNow.AddSeconds(15)
        do {
            Start-Sleep -Milliseconds 100
            $files = @(Get-ChildItem -LiteralPath $library -File -Filter '*.ttf')
        } until ($files.Count -eq 2 -or [datetime]::UtcNow -gt $limit)
        if ($files.Count -ne 2) { throw "Expected two imported files, got $($files.Count)" }
        $expected = @( @($first,$second) | ForEach-Object { (Get-FileHash -LiteralPath $_).Hash })
        $actual = @($files | ForEach-Object { (Get-FileHash -LiteralPath $_.FullName).Hash })
        if (Compare-Object -ReferenceObject $expected -DifferenceObject $actual) { throw 'Font hashes changed' }
        Start-Sleep -Milliseconds 600
        Close-StudioCheck $window 'after-import'
        python -c "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; assert db.execute('select count(*) from fonts where missing=0 and installed=1').fetchone()[0]==2; db.close(); print('IMPORT verified two hashes, both Arial weights detected as installed, database integrity OK')" $database
        if ($LASTEXITCODE -ne 0) { throw 'Import validation failed' }
        python -c "import json,sqlite3,sys; db=sqlite3.connect(sys.argv[1]); tags=[json.loads(t) for (t,) in db.execute('select languages from fonts where missing=0 and installed=1')]; assert len(tags)==2 and all({'he','en'} <= set(t) for t in tags), tags; db.close(); print('LANGUAGE packaged EXE detected English and Hebrew in both Arial weights')" $database
        if ($LASTEXITCODE -ne 0) { throw 'Language validation failed' }
    }
    # The first automatic scan starts 1.8 s after catalog initialization.
    $window = Start-StudioCheck
    Start-Sleep -Milliseconds 2300
    Close-StudioCheck $window 'during-startup-scan'
    $savedScale = $env:QT_SCALE_FACTOR
    try {
        if (-not $Baseline) { $env:QT_SCALE_FACTOR = "1.5" }
        $window = Start-StudioCheck
    } finally {
        $env:QT_SCALE_FACTOR = $savedScale
    }
    Start-Sleep -Milliseconds 400
    Close-StudioCheck $window 'idle'
    python -c "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; print('REOPEN integrity OK, rows=',db.execute('select count(*) from fonts').fetchone()[0]); db.close()" $database
    if ($LASTEXITCODE -ne 0) { throw 'Reopen validation failed' }
} finally {
    Get-Process -Name FontStudio -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $exe } | Stop-Process -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

param(
    [string]$WorkingPython = '',
    [string]$FFmpegFolder = ''
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
function Step([string]$Message) { Write-Host "`n==> $Message" -ForegroundColor Cyan }
function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed (exit $LASTEXITCODE): $Exe $($Arguments -join ' ')" }
}
try {
    Step 'Verify complete development source package'
    $requiredFiles = @('assets\logo.png','assets\logo.ico','bot.py','music_library.py','audio_engine.py','voice_manager.py','playback_controller.py','desktop.py','worker.py','runtime_paths.py','config_loader.py','setup_gui.py','build_probe.py','private_config.example.json','USER_GUIDE.md','THIRD_PARTY.md')
    $missingFiles = @($requiredFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $_) -PathType Leaf) })
    if ($missingFiles.Count -gt 0) { throw ('Incomplete development source folder. Missing: ' + ($missingFiles -join ', ') + '. Extract the complete development source package before building.') }
    Step 'Choose the working Python environment'
    if (-not $WorkingPython) {
        $candidates = @((Join-Path $PSScriptRoot '.venv\Scripts\python.exe'), (Join-Path (Split-Path $PSScriptRoot -Parent) '.venv\Scripts\python.exe'))
        $WorkingPython = $candidates | Where-Object { Test-Path $_ -PathType Leaf } | Select-Object -First 1
    }
    if (-not $WorkingPython) {
        $WorkingPython = Read-Host 'Paste the full path to the working bot .venv\Scripts\python.exe'
    }
    $WorkingPython = $WorkingPython.Trim().Trim('"')
    if (-not (Test-Path $WorkingPython -PathType Leaf)) { throw 'Working Python executable not found.' }
    $WorkingPython = (Resolve-Path $WorkingPython).Path
    Invoke-Checked $WorkingPython @('build_probe.py')
    Invoke-Checked $WorkingPython @('-m','pip','check')
    $freeze = & $WorkingPython -m pip freeze
    if ($LASTEXITCODE -ne 0 -or -not $freeze) { throw 'Could not capture the working packages.' }
    # Capture only installed package versions; reject editable or path-based dependencies.
    $lock = @($freeze | Where-Object { $_ -notmatch '^\s*#' -and $_ -notmatch '^\s*$' -and $_ -notmatch '^(?i:pyinstaller|pyinstaller-hooks-contrib|altgraph|pefile|pywin32-ctypes|pystray|pillow)==' })
    if ($lock | Where-Object { $_ -notmatch '^[A-Za-z0-9_.-]+==[^\s]+$' }) { throw 'Working environment has non-version-pinned packages. Use a clean working Dnkey Radio venv.' }
    if (-not ($lock | Where-Object { $_ -match '^discord\.py==' }) -or -not ($lock | Where-Object { $_ -match '^davey==' }) -or -not ($lock | Where-Object { $_ -match '^PyNaCl==' })) { throw 'Working environment is missing required packages.' }
    $lock | Set-Content -Encoding ASCII 'requirements.lock.txt'
    Write-Host 'Captured the working environment in requirements.lock.txt (no token or settings).'
    Step 'Create an isolated build environment'
    $buildVenv = Join-Path $PSScriptRoot '.build-venv'
    # Never alter the real radio environment. Only the dedicated build venv is reset.
    Invoke-Checked $WorkingPython @('-m','venv','--clear',$buildVenv)
    $python = Join-Path $buildVenv 'Scripts\python.exe'
    Invoke-Checked $python @('-m','pip','install','--upgrade','pip')
    Invoke-Checked $python @('-m','pip','install','--only-binary=:all:','-r','requirements.lock.txt','PyInstaller==6.22.3','pystray==0.19.5','Pillow==13.0.0')
    Invoke-Checked $python @('-m','pip','check')
    # Fail early if the native CFFI extension is missing in the build environment.
    Invoke-Checked $python @('-c','import _cffi_backend; import nacl.bindings')
    Write-Host 'Native CFFI and PyNaCl imports passed.'
    # Resolve the exact native extension from this build interpreter, never from
    # another Python installation. Explicitly bundle it as a binary below.
    $cffiBackend = & $python -c 'import _cffi_backend; print(_cffi_backend.__file__)'
    if ($LASTEXITCODE -ne 0 -or -not $cffiBackend) { throw 'Could not locate the CFFI native extension in the build environment.' }
    $cffiBackend = (Resolve-Path -LiteralPath ([string]$cffiBackend).Trim()).Path
    if (-not (Test-Path -LiteralPath $cffiBackend -PathType Leaf) -or [IO.Path]::GetExtension($cffiBackend) -ne '.pyd') { throw "Unexpected CFFI native extension: $cffiBackend" }
    $cffiMapping = "${cffiBackend}:."
    Write-Host "CFFI native binary: $cffiBackend"
    Invoke-Checked $python @('-c','import pystray; from PIL import Image, ImageTk; import sys; Image.open(sys.argv[1]).load()',(Join-Path $PSScriptRoot 'assets\logo.png'))
    $buildLock = & $python -m pip freeze
    if ($LASTEXITCODE -ne 0) { throw 'Could not capture builder packages.' }
    $buildLock | Set-Content -Encoding ASCII 'build-environment.lock.txt'
    Step 'Locate FFmpeg and FFprobe'
    if (-not $FFmpegFolder -and (Test-Path 'FFmpeg\bin\ffmpeg.exe') -and (Test-Path 'FFmpeg\bin\ffprobe.exe')) { $FFmpegFolder = Join-Path $PSScriptRoot 'FFmpeg' }
    if (-not $FFmpegFolder) {
        Write-Host 'For a distributable build, use the complete extracted FFmpeg Windows ZIP (with license and documentation).'
        Write-Host 'Official download links: https://ffmpeg.org/download.html'
        $FFmpegFolder = Read-Host 'Paste the extracted FFmpeg folder containing bin\ffmpeg.exe and bin\ffprobe.exe (or Enter to use installed PATH binaries for local testing)'
    }
    $FFmpegFolder = $FFmpegFolder.Trim().Trim('"')
    $fromPath = -not $FFmpegFolder
    if ($fromPath) {
        $ffmpeg = (Get-Command ffmpeg.exe -ErrorAction Stop).Source
        $ffprobe = (Get-Command ffprobe.exe -ErrorAction Stop).Source
        Write-Warning 'PATH binaries are for local testing only. Before public release, bundle the correct licenses, corresponding source and redistribution notices.'
    } else {
        $FFmpegFolder = (Resolve-Path $FFmpegFolder).Path
        $ffmpeg = Join-Path $FFmpegFolder 'bin\ffmpeg.exe'
        $ffprobe = Join-Path $FFmpegFolder 'bin\ffprobe.exe'
        if (-not (Test-Path $ffmpeg) -or -not (Test-Path $ffprobe)) { throw 'FFmpeg folder must contain bin\ffmpeg.exe and bin\ffprobe.exe.' }
    }
    Invoke-Checked $ffmpeg @('-version')
    Invoke-Checked $ffprobe @('-version')
    Step 'Freeze the desktop controller and radio worker'
    # Staging is separate from any earlier dist folder, so a failed build cannot overwrite a release.
    $stage = Join-Path $PSScriptRoot ('.stage-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $stage | Out-Null
    $buildDir = Join-Path $stage 'pyinstaller'
    $tempDist = Join-Path $stage 'dist'
    $specDir = Join-Path $stage 'spec'
    New-Item -ItemType Directory -Path $specDir | Out-Null
    $common = @('-m','PyInstaller','--noconfirm','--clean','--noupx','--onedir','--distpath',$tempDist,'--workpath',$buildDir,'--specpath',$specDir)
    # PyInstaller resolves relative data paths against the generated spec directory.
    # Supply absolute source paths, even when the project is in a folder with spaces.
    $assetsDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'assets')).Path
    $logoIcon = Join-Path $assetsDir 'logo.ico'
    $logoPng = Join-Path $assetsDir 'logo.png'
    if (-not (Test-Path -LiteralPath $logoIcon -PathType Leaf) -or -not (Test-Path -LiteralPath $logoPng -PathType Leaf)) { throw 'Missing assets\logo.ico or assets\logo.png. Extract the tray update into the builder folder.' }
    $desktopSource = Join-Path $PSScriptRoot 'desktop.py'
    $assetMapping = "${assetsDir}:assets"
    Invoke-Checked $python ($common + @('--windowed','--name','DnkeyRadio','--icon',$logoIcon,'--add-data',$assetMapping,'--hidden-import','pystray._win32',$desktopSource))
    Invoke-Checked $python ($common + @('--console','--name','DnkeyRadioWorker','--collect-all','discord','--collect-all','davey','--collect-all','nacl','--collect-all','cffi','--hidden-import','_cffi_backend','--add-binary',$cffiMapping,'--hidden-import','audioop','--copy-metadata','discord.py','--copy-metadata','davey','--copy-metadata','PyNaCl',(Join-Path $PSScriptRoot 'worker.py')))
    $app = Join-Path $tempDist 'DnkeyRadio'
    foreach ($name in @('logo.png','logo.ico')) {
        $bundledLogo = Join-Path $app ('_internal\assets\' + $name)
        if (-not (Test-Path -LiteralPath $bundledLogo -PathType Leaf)) { throw "Bundled logo not found: $bundledLogo" }
    }
    Move-Item (Join-Path $tempDist 'DnkeyRadioWorker') (Join-Path $app 'worker')
    # Verify that the exact CFFI extension is in the frozen worker's import root.
    $bundledCffi = Join-Path $app ('worker\_internal\' + [IO.Path]::GetFileName($cffiBackend))
    if (-not (Test-Path -LiteralPath $bundledCffi -PathType Leaf)) { throw "CFFI binary missing from frozen worker: $bundledCffi" }
    Write-Host "Bundled CFFI native binary verified: $bundledCffi" -ForegroundColor Green
    $audio = Join-Path $app 'FFmpeg'
    if ($fromPath) {
        New-Item -ItemType Directory -Path (Join-Path $audio 'bin') -Force | Out-Null
        Copy-Item $ffmpeg (Join-Path $audio 'bin\ffmpeg.exe')
        Copy-Item $ffprobe (Join-Path $audio 'bin\ffprobe.exe')
        'Local testing only: PATH binaries were copied. Do not distribute until you meet the FFmpeg license and source requirements.' | Set-Content (Join-Path $audio 'REDISTRIBUTION_REQUIRED.txt')
    } else {
        Copy-Item $FFmpegFolder $audio -Recurse
    }
    New-Item -ItemType Directory -Path (Join-Path $app 'dnkeyRadio') | Out-Null
    Copy-Item 'private_config.example.json','USER_GUIDE.md','requirements.lock.txt','build-environment.lock.txt','THIRD_PARTY.md' $app
    Step 'Test the frozen executable (no Discord token required)'
    Invoke-Checked (Join-Path $app 'worker\DnkeyRadioWorker.exe') @('--self-test')
    # Timestamped output keeps any old app, its music and config intact.
    $releaseRoot = Join-Path $PSScriptRoot ('release-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    if (Test-Path $releaseRoot) { $releaseRoot += '-' + [Guid]::NewGuid().ToString('N').Substring(0,8) }
    New-Item -ItemType Directory -Path $releaseRoot | Out-Null
    Move-Item $app $releaseRoot
    $app = Join-Path $releaseRoot 'DnkeyRadio'
    Compress-Archive -LiteralPath $app -DestinationPath (Join-Path $releaseRoot 'DnkeyRadio-Windows-x64.zip') -CompressionLevel Optimal
    Remove-Item $stage -Recurse -Force
    Step 'Build completed'
    Write-Host "Executable: $app\DnkeyRadio.exe" -ForegroundColor Green
    Write-Host "ZIP: $releaseRoot\DnkeyRadio-Windows-x64.zip"
    Write-Host 'Test live Discord playback and review third-party license/source obligations before public release.'
    Start-Process explorer.exe -ArgumentList ('"' + $releaseRoot + '"')
    exit 0
} catch {
    Write-Host "`nBUILD FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Your existing radio and virtual environment were not modified.'
    exit 1
}

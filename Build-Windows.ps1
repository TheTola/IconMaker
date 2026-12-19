[CmdletBinding()]
param(
    [string]$InnoCompiler
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Invoke-BuildCommand {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$(Split-Path -Leaf $Executable) exited with code $LASTEXITCODE."
    }
}

function Find-InnoCompiler {
    param([string]$RequestedPath)
    if ($RequestedPath) {
        return (Get-Item -LiteralPath $RequestedPath).FullName
    }
    $onPath = Get-Command ISCC.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($onPath) {
        return $onPath.Source
    }
    $candidates = @(
        (Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Inno Setup 6\ISCC.exe')
        (Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Inno Setup 6\ISCC.exe')
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return $candidate
        }
    }
    throw 'Install Inno Setup 6 or pass the path to ISCC.exe with -InnoCompiler.'
}

function Confirm-ArtifactVersion {
    param([string]$Path, [version]$ExpectedVersion)
    $metadata = (Get-Item -LiteralPath $Path).VersionInfo
    $fileVersion = [version]::new(
        $metadata.FileMajorPart, $metadata.FileMinorPart, $metadata.FileBuildPart, $metadata.FilePrivatePart
    )
    $productVersion = [version]::new(
        $metadata.ProductMajorPart, $metadata.ProductMinorPart, $metadata.ProductBuildPart, $metadata.ProductPrivatePart
    )
    if ($fileVersion -ne $ExpectedVersion -or $productVersion -ne $ExpectedVersion) {
        throw "$Path has file version $fileVersion and product version $productVersion. Expected $ExpectedVersion."
    }
    Write-Host "Verified $ExpectedVersion in $Path"
}

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'This command builds the Windows release. Run it on Windows.'
}

$projectRoot = (Resolve-Path -LiteralPath $PSScriptRoot).ProviderPath
$compiler = Find-InnoCompiler $InnoCompiler
Push-Location -LiteralPath $projectRoot
try {
    $buildDirectories = @(
        'build', 'build\release-dist', 'build\release-dist\IconMaker',
        'build\release-work', 'build\release-work\IconMaker', 'build\release-installer'
    )
    $rootPrefix = $projectRoot.TrimEnd('\') + '\'
    foreach ($directory in $buildDirectories) {
        $target = [IO.Path]::GetFullPath((Join-Path $projectRoot $directory))
        if (-not $target.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Build output is outside the project directory. $target"
        }
        if (Test-Path -LiteralPath $target) {
            $item = Get-Item -LiteralPath $target -Force
            if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Build output must be a local directory in this checkout. $target"
            }
            if ($directory -eq 'build\release-dist\IconMaker' -and
                ($item.Attributes -band [IO.FileAttributes]::ReadOnly)) {
                # Explorer uses ReadOnly to enable the folder icon. PyInstaller replaces this directory.
                $item.Attributes = $item.Attributes -band (-bnot [IO.FileAttributes]::ReadOnly)
            }
        }
    }

    $python = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $launcher) {
            throw 'Install 64-bit Python 3.13 with the Python launcher for Windows.'
        }
        Invoke-BuildCommand $launcher.Source @('-3.13', '-m', 'venv', '.venv')
    }
    $pythonVersion = & $python -B -c 'import platform; print(platform.python_version(), platform.architecture()[0])'
    if ($LASTEXITCODE -ne 0 -or $pythonVersion -notmatch '^3\.13\.\d+ 64bit$') {
        throw "The project virtual environment must use 64-bit Python 3.13. Found $pythonVersion."
    }
    Write-Host "Using Python $pythonVersion"
    Invoke-BuildCommand $python @(
        '-B', '-m', 'pip', '--disable-pip-version-check', 'install', '--only-binary=:all:', '-r', 'requirements-windows.txt'
    )

    # Read the frozen release identity without advancing the development patch counter.
    $releaseVersion = & $python -B -c 'import sys; import PySide6.QtCore; sys.frozen = True; sys._MEIPASS = None; from AppIdentity import APP_RELEASE_VERSION; print(APP_RELEASE_VERSION)'
    if ($LASTEXITCODE -ne 0 -or $releaseVersion -notmatch '^\d+\.\d+\.\d+$') {
        throw 'Could not read the release version from AppIdentity.py.'
    }
    $installerVersion = [regex]::Match(
        (Get-Content -LiteralPath 'IconMaker.iss' -Raw), '(?m)^#define\s+AppVersion\s+"([^"]+)"'
    ).Groups[1].Value
    if ($installerVersion -ne $releaseVersion) {
        throw "IconMaker.iss declares $installerVersion while AppIdentity.py declares $releaseVersion."
    }
    $expectedVersion = [version]("$releaseVersion.0")

    Write-Host "Building the IconForge $releaseVersion package"
    Invoke-BuildCommand $python @(
        '-B', '-m', 'PyInstaller', '--noconfirm', '--log-level', 'WARN',
        '--distpath', 'build\release-dist', '--workpath', 'build\release-work', 'IconMaker.spec'
    )
    $application = Join-Path $projectRoot 'build\release-dist\IconMaker\IconMaker.exe'
    Confirm-ArtifactVersion $application $expectedVersion

    Write-Host "Building the IconForge $releaseVersion installer"
    Invoke-BuildCommand $compiler @('/Q', 'IconMaker.iss')
    $installer = Join-Path $projectRoot "build\release-installer\IconForge-Setup-$releaseVersion.exe"
    Confirm-ArtifactVersion $installer $expectedVersion
} finally {
    Pop-Location
}

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Engine", "Full")]
    [string]$Target,
    [string]$Version,
    [switch]$InstallBuildRequirements
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Write-Utf8NoBom {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$Text)
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $Text, $encoding)
}

function Remove-BuildDirectory {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$AllowedRoot)
    $fullPath = [System.IO.Path]::GetFullPath($Path)
    $fullRoot = [System.IO.Path]::GetFullPath($AllowedRoot).TrimEnd('\') + '\'
    if (-not $fullPath.StartsWith($fullRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to clean a path outside the repository build root: $fullPath"
    }
    if (Test-Path -LiteralPath $fullPath) {
        Remove-Item -LiteralPath $fullPath -Recurse -Force
    }
}

function Read-VersionValue {
    param([Parameter(Mandatory = $true)][string]$Path)
    $values = @{}
    foreach ($line in [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
        $parts = $trimmed.Split('=', 2)
        if ($parts.Count -ne 2) { throw "Invalid VERSION line: $line" }
        $values[$parts[0].Trim()] = $parts[1].Trim()
    }
    return $values
}

function New-ZipWithRetry {
    param([string]$SourceRoot, [string]$DestinationPath)
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $DestinationPath) { Remove-Item -LiteralPath $DestinationPath -Force }
    $zipStream = [System.IO.File]::Open(
        $DestinationPath,
        [System.IO.FileMode]::CreateNew,
        [System.IO.FileAccess]::Write,
        [System.IO.FileShare]::None
    )
    $archive = [System.IO.Compression.ZipArchive]::new(
        $zipStream,
        [System.IO.Compression.ZipArchiveMode]::Create,
        $false
    )
    $completed = $false
    try {
        foreach ($directory in Get-ChildItem -LiteralPath $SourceRoot -Recurse -Directory) {
            $relative = $directory.FullName.Substring($SourceRoot.Length).TrimStart('\').Replace('\', '/') + '/'
            [void]$archive.CreateEntry($relative)
        }
        foreach ($file in Get-ChildItem -LiteralPath $SourceRoot -Recurse -File) {
            [byte[]]$bytes = $null
            for ($attempt = 1; $attempt -le 20; $attempt++) {
                try {
                    $source = [System.IO.File]::Open(
                        $file.FullName,
                        [System.IO.FileMode]::Open,
                        [System.IO.FileAccess]::Read,
                        [System.IO.FileShare]::ReadWrite
                    )
                    try {
                        $memory = [System.IO.MemoryStream]::new()
                        try {
                            $source.CopyTo($memory)
                            $bytes = $memory.ToArray()
                        } finally { $memory.Dispose() }
                    } finally { $source.Dispose() }
                    break
                } catch [System.IO.IOException] {
                    Start-Sleep -Milliseconds 250
                }
            }
            if ($null -eq $bytes) { throw "Unable to read package file after retries: $($file.FullName)" }
            $relative = $file.FullName.Substring($SourceRoot.Length).TrimStart('\').Replace('\', '/')
            $entry = $archive.CreateEntry($relative, [System.IO.Compression.CompressionLevel]::Optimal)
            $entryStream = $entry.Open()
            try { $entryStream.Write($bytes, 0, $bytes.Length) }
            finally { $entryStream.Dispose() }
        }
        $completed = $true
    } finally {
        $archive.Dispose()
        $zipStream.Dispose()
        if (-not $completed -and (Test-Path -LiteralPath $DestinationPath)) {
            Remove-Item -LiteralPath $DestinationPath -Force
        }
    }
}

$repoRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
if ($env:OS -ne "Windows_NT") { throw "Builds are supported only on Windows." }
if (-not [Environment]::Is64BitProcess) { throw "Use 64-bit PowerShell and Python." }

$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project virtualenv Python was not found: $python"
}
$requirements = Join-Path $repoRoot "requirements-build.txt"
if ($InstallBuildRequirements) {
    & $python -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "Failed to install build requirements." }
} else {
    & $python -c "import PyInstaller"
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller is missing. Install requirements-build.txt or use -InstallBuildRequirements."
    }
}

$rootVersion = Read-VersionValue (Join-Path $repoRoot "VERSION")
$version = if ($Version) { $Version.Trim() } else { [string]$rootVersion["version"] }
if (-not $version -or $version -notmatch '^[0-9A-Za-z][0-9A-Za-z._-]*$') {
    throw "The version is empty or contains unsafe characters: $version"
}
$sourceCommit = (& git -C $repoRoot rev-parse --short HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or -not $sourceCommit) { throw "Unable to read the Git commit." }
$buildDate = Get-Date -Format "yyyy-MM-ddTHH:mm:ssK"

$buildBase = Join-Path $repoRoot "build"
$distBase = Join-Path $repoRoot "dist"
$releaseBase = Join-Path $repoRoot "release"
$workPath = Join-Path $buildBase $Target
$stageRoot = Join-Path $buildBase "package-$Target"
$distPath = Join-Path $distBase $Target
foreach ($item in @($workPath, $stageRoot)) { Remove-BuildDirectory $item $buildBase }
Remove-BuildDirectory $distPath $distBase
New-Item -ItemType Directory -Path $workPath, $stageRoot, $distPath, $releaseBase -Force | Out-Null

$specName = if ($Target -eq "Engine") { "rpa_engine.spec" } else { "rpa_full.spec" }
$specPath = Join-Path $repoRoot "packaging\$specName"
& $python -m PyInstaller --noconfirm --clean --workpath $workPath --distpath $distPath $specPath
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed: $Target" }

$builtApp = Join-Path $distPath "app"
if (-not (Test-Path -LiteralPath $builtApp -PathType Container)) {
    throw "PyInstaller did not produce the app directory: $builtApp"
}
Copy-Item -LiteralPath $builtApp -Destination (Join-Path $stageRoot "app") -Recurse

$configDir = Join-Path $stageRoot "config"
New-Item -ItemType Directory -Path $configDir -Force | Out-Null
$engineExample = Join-Path $repoRoot "config\rpa_engine.example.json"
Copy-Item -LiteralPath $engineExample -Destination (Join-Path $configDir "rpa_engine.example.json")
Copy-Item -LiteralPath $engineExample -Destination (Join-Path $configDir "rpa_engine.json")
if ($Target -eq "Full") {
    $apiExample = Join-Path $repoRoot "config\rpa_api.example.json"
    Copy-Item -LiteralPath $apiExample -Destination (Join-Path $configDir "rpa_api.example.json")
    Copy-Item -LiteralPath $apiExample -Destination (Join-Path $configDir "rpa_api.json")
    foreach ($script in @("start-api.cmd", "stop-api.cmd", "status-api.cmd")) {
        Copy-Item -LiteralPath (Join-Path $repoRoot $script) -Destination (Join-Path $stageRoot $script)
    }
}

foreach ($directory in @("generated", "flows", "var")) {
    New-Item -ItemType Directory -Path (Join-Path $stageRoot $directory) -Force | Out-Null
}
New-Item -ItemType Directory -Path (Join-Path $stageRoot "var\rpa_engine\logs") -Force | Out-Null
if ($Target -eq "Full") {
    New-Item -ItemType Directory -Path (Join-Path $stageRoot "static") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $stageRoot "var\rpa_api\logs"), (Join-Path $stageRoot "var\rpa_api\jobs") -Force | Out-Null
}

Copy-Item -LiteralPath (Join-Path $repoRoot "README.md") -Destination (Join-Path $stageRoot "README.md")
$packagingGuide = Join-Path $repoRoot "docs\PACKAGING.md"
if (Test-Path -LiteralPath $packagingGuide -PathType Leaf) {
    $docsDir = Join-Path $stageRoot "docs"
    New-Item -ItemType Directory -Path $docsDir -Force | Out-Null
    Copy-Item -LiteralPath $packagingGuide -Destination (Join-Path $docsDir "PACKAGING.md")
}
$versionText = "version=$version`nbuild_date=$buildDate`nplatform=windows-x64`nsource_commit=$sourceCommit`n"
Write-Utf8NoBom -Path (Join-Path $stageRoot "VERSION") -Text $versionText

$zipName = "RpaPortable-$Target-$version-win-x64.zip"
$zipPath = Join-Path $releaseBase $zipName
New-ZipWithRetry -SourceRoot $stageRoot -DestinationPath $zipPath
Write-Host "Build completed: $zipPath"

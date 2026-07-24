[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Engine", "Full")]
    [string]$Target,
    [Parameter(Mandatory = $true)]
    [string]$PackagePath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Assert-Exists {
    param([string]$Path, [string]$Description)
    if (-not (Test-Path -LiteralPath $Path)) { throw "Package item is missing ($Description): $Path" }
}

function Write-Utf8NoBom {
    param([string]$Path, [string]$Text)
    [System.IO.File]::WriteAllText($Path, $Text, [System.Text.UTF8Encoding]::new($false))
}

function Assert-StrictUtf8 {
    param([string]$Root)
    $decoder = [System.Text.UTF8Encoding]::new($false, $true)
    $extensions = @('.json', '.md', '.cmd', '.txt', '.log')
    foreach ($file in Get-ChildItem -LiteralPath $Root -Recurse -File) {
        if ($file.Name -ne 'VERSION' -and $extensions -notcontains $file.Extension.ToLowerInvariant()) { continue }
        $bytes = [System.IO.File]::ReadAllBytes($file.FullName)
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
            throw "Text file contains a UTF-8 BOM: $($file.FullName)"
        }
        [void]$decoder.GetString($bytes)
    }
}

function Get-FreeTcpPort {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    try { return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port }
    finally { $listener.Stop() }
}

function Expand-ZipWithRetry {
    param([string]$ZipPath, [string]$Destination)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $destinationRoot = [System.IO.Path]::GetFullPath($Destination).TrimEnd('\') + '\'
    $archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        foreach ($entry in $archive.Entries) {
            $relative = $entry.FullName.Replace('/', '\')
            $target = [System.IO.Path]::GetFullPath((Join-Path $Destination $relative))
            if (-not $target.StartsWith($destinationRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "ZIP entry escapes the extraction root: $($entry.FullName)"
            }
            if (-not $entry.Name) {
                New-Item -ItemType Directory -Path $target -Force | Out-Null
                continue
            }
            New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
            $extracted = $false
            for ($attempt = 1; $attempt -le 20; $attempt++) {
                try {
                    $source = $entry.Open()
                    try {
                        $destinationStream = [System.IO.File]::Open(
                            $target,
                            [System.IO.FileMode]::Create,
                            [System.IO.FileAccess]::Write,
                            [System.IO.FileShare]::None
                        )
                        try { $source.CopyTo($destinationStream) }
                        finally { $destinationStream.Dispose() }
                    } finally { $source.Dispose() }
                    $extracted = $true
                    break
                } catch [System.IO.IOException] {
                    Start-Sleep -Milliseconds 250
                }
            }
            if (-not $extracted) { throw "Unable to extract ZIP entry after retries: $($entry.FullName)" }
        }
    } finally {
        $archive.Dispose()
    }
}

function Invoke-PackagedProcess {
    param(
        [string]$Executable,
        [string[]]$Arguments,
        [AllowNull()][string]$StandardInput,
        [int]$TimeoutSeconds = 60
    )
    $quotedArguments = foreach ($argument in $Arguments) {
        if ($argument.Contains('"')) { throw "Process argument contains an unsupported quote: $argument" }
        '"' + $argument + '"'
    }
    $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $Executable
    $startInfo.Arguments = $quotedArguments -join ' '
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardInput = $null -ne $StandardInput
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $startInfo
    if (-not $process.Start()) { throw "Unable to start packaged process: $Executable" }
    try {
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if ($null -ne $StandardInput) {
            $inputBytes = [System.Text.UTF8Encoding]::new($false).GetBytes($StandardInput)
            $process.StandardInput.BaseStream.Write($inputBytes, 0, $inputBytes.Length)
            $process.StandardInput.BaseStream.Flush()
            $process.StandardInput.Close()
        }
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            $process.Kill()
            throw "Packaged process timed out: $Executable"
        }
        $stdout = $stdoutTask.Result
        $stderr = $stderrTask.Result
        return [PSCustomObject]@{
            ExitCode = $process.ExitCode
            Stdout = $stdout
            Stderr = $stderr
        }
    } finally {
        $process.Dispose()
    }
}

$zipPath = (Resolve-Path -LiteralPath $PackagePath).Path
$tempBase = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
$extractRoot = Join-Path $env:TEMP ("rpa-package-verify-" + [Guid]::NewGuid().ToString('N'))
$resolvedExtract = [System.IO.Path]::GetFullPath($extractRoot)
if (-not $resolvedExtract.StartsWith($tempBase, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Extraction path is outside the system temp directory: $resolvedExtract"
}
New-Item -ItemType Directory -Path $extractRoot -Force | Out-Null
$originalPath = $env:PATH
$apiStarted = $false
$apiExe = $null
$apiConfigPath = $null

try {
    Expand-ZipWithRetry -ZipPath $zipPath -Destination $extractRoot
    $appDir = Join-Path $extractRoot "app"
    $internalDir = Join-Path $appDir "_internal"
    $engineExe = Join-Path $appDir "RpaEngine.exe"
    Assert-Exists $engineExe " RpaEngine.exe"
    Assert-Exists $internalDir "shared _internal directory"
    foreach ($directory in @('config', 'generated', 'flows', 'var')) {
        Assert-Exists (Join-Path $extractRoot $directory) "$directory directory"
    }
    Assert-Exists (Join-Path $extractRoot 'VERSION') " VERSION"
    Assert-Exists (Join-Path $extractRoot 'README.md') " README.md"
    Assert-Exists (Join-Path $extractRoot 'docs\PACKAGING.md') " docs\PACKAGING.md"

    $pythonFiles = Get-ChildItem -LiteralPath $extractRoot -Recurse -File | Where-Object {
        $_.Extension -in @('.py', '.pyc') -and -not $_.FullName.StartsWith(
            [System.IO.Path]::GetFullPath($internalDir).TrimEnd('\') + '\',
            [System.StringComparison]::OrdinalIgnoreCase
        )
    }
    if ($pythonFiles) { throw "Python source exists outside _internal: $($pythonFiles[0].FullName)" }
    $venvDirectories = Get-ChildItem -LiteralPath $extractRoot -Recurse -Directory | Where-Object { $_.Name -eq '.venv' }
    if ($venvDirectories) { throw "Package contains a virtualenv: $($venvDirectories[0].FullName)" }

    Assert-StrictUtf8 $extractRoot
    foreach ($file in Get-ChildItem -LiteralPath $extractRoot -Recurse -File) {
        if ($file.FullName.StartsWith([System.IO.Path]::GetFullPath($internalDir), [System.StringComparison]::OrdinalIgnoreCase)) { continue }
        if ($file.Extension.ToLowerInvariant() -notin @('.json', '.md', '.cmd', '.txt', '.log') -and $file.Name -ne 'VERSION') { continue }
        $text = [System.IO.File]::ReadAllText($file.FullName, [System.Text.Encoding]::UTF8)
        if ($text.Contains('D:\git\rpa-py')) { throw "Build-machine path leaked into package: $($file.FullName)" }
        if ($text.Contains('TOP_SECRET_TEST_VALUE') -or $text.Contains('AccessApiKey=')) {
            throw "Package may contain a test value or access key: $($file.FullName)"
        }
    }

    if ($Target -eq 'Engine') {
        if (Test-Path -LiteralPath (Join-Path $appDir 'RpaApi.exe')) { throw "Engine package must not contain RpaApi.exe" }
        if (Test-Path -LiteralPath (Join-Path $extractRoot 'config\rpa_api.json')) { throw "Engine package must not contain API configuration" }
        foreach ($script in @('start-api.cmd', 'stop-api.cmd', 'status-api.cmd')) {
            if (Test-Path -LiteralPath (Join-Path $extractRoot $script)) { throw "Engine package must not contain $script" }
        }
    } else {
        $apiExe = Join-Path $appDir 'RpaApi.exe'
        Assert-Exists $apiExe " RpaApi.exe"
        foreach ($script in @('start-api.cmd', 'stop-api.cmd', 'status-api.cmd')) {
            Assert-Exists (Join-Path $extractRoot $script) " $script"
        }
        $internalDirectories = @(Get-ChildItem -LiteralPath $appDir -Directory | Where-Object { $_.Name -eq '_internal' })
        if ($internalDirectories.Count -ne 1) { throw "Full package must contain exactly one shared _internal directory" }
    }

    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $smokeFlow = Join-Path $extractRoot 'flows\package-smoke\run.py'
    $smokeJob = Join-Path $extractRoot 'var\package-smoke-job'
    New-Item -ItemType Directory -Path (Split-Path -Parent $smokeFlow), $smokeJob -Force | Out-Null
    Write-Utf8NoBom $smokeFlow "def run_once(value):`n    expected = '\u6bcf\u80a1\u80a1\u5229(\u7a0e\u524d)'`n    if value != expected:`n        raise RuntimeError('unicode pipe mismatch: ' + ascii(value))`n    print('PACKAGE_SMOKE_OK UNICODE_PIPE_OK', flush=True)`n"
    $unicodeValue = -join @(
        [char]0x6bcf, [char]0x80a1, [char]0x80a1, [char]0x5229,
        [char]0x0028, [char]0x7a0e, [char]0x524d, [char]0x0029
    )
    $enginePayload = @{ params = @(@{ value = $unicodeValue }) } | ConvertTo-Json -Depth 4 -Compress
    $engineResult = Invoke-PackagedProcess -Executable $engineExe -Arguments @(
        "run-job", "--script", $smokeFlow, "--job-dir", $smokeJob
    ) -StandardInput $enginePayload -TimeoutSeconds 60
    if ($engineResult.ExitCode -ne 0) {
        throw "Packaged RpaEngine run-job failed with exit code $($engineResult.ExitCode): $($engineResult.Stderr)"
    }
    $replayLog = Join-Path $smokeJob 'replay.log'
    Assert-Exists $replayLog "Engine smoke replay.log"
    if (-not ([System.IO.File]::ReadAllText($replayLog, [System.Text.Encoding]::UTF8).Contains('PACKAGE_SMOKE_OK'))) {
        throw "Engine smoke log does not contain the success marker"
    }

    if ($Target -eq 'Full') {
        $port = Get-FreeTcpPort
        $apiConfigPath = Join-Path $extractRoot 'config\rpa_api.verify.json'
        $apiConfig = @{
            host = '127.0.0.1'
            port = $port
            default_script_root = 'flows'
            allowed_script_roots = @('flows')
            engine_executable = 'app/RpaEngine.exe'
            data_dir = 'var/rpa_api-verify'
            cancel_grace_seconds = 1
            shutdown_grace_seconds = 8
            job_timeout_seconds = 60
            max_queue_size = 10
            max_params_rows = 10
            job_retention_days = 15
            log_retention_days = 15
        } | ConvertTo-Json -Depth 4
        Write-Utf8NoBom $apiConfigPath ($apiConfig + "`n")
        $startResult = Invoke-PackagedProcess -Executable $apiExe -Arguments @("start", "--config", $apiConfigPath) -StandardInput $null
        if ($startResult.ExitCode -ne 0) { throw "Packaged RpaApi start failed: $($startResult.Stderr)" }
        $apiStarted = $true
        $statusResult = Invoke-PackagedProcess -Executable $apiExe -Arguments @("status", "--config", $apiConfigPath) -StandardInput $null
        if ($statusResult.ExitCode -ne 0) { throw "Packaged RpaApi status failed: $($statusResult.Stderr)" }
        $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$port/health" -TimeoutSec 5
        if ($response.StatusCode -ne 200 -or $response.Content -notmatch 'healthy') { throw "Packaged API health check failed" }
        $createResponse = Invoke-RestMethod -Method Post `
            -Uri "http://127.0.0.1:$port/api/v1/replays" `
            -ContentType 'application/json; charset=utf-8' `
            -Body '{"script":"package-smoke","params":[{"value":"\u6bcf\u80a1\u80a1\u5229(\u7a0e\u524d)"}]}' `
            -TimeoutSec 10
        $jobId = [string]$createResponse.job_id
        if (-not $jobId) { throw "Packaged API did not return a job_id" }
        $terminalStatuses = @('succeeded', 'failed', 'cancelled', 'interrupted')
        $jobDeadline = [DateTime]::UtcNow.AddSeconds(60)
        do {
            Start-Sleep -Milliseconds 250
            $jobResponse = Invoke-RestMethod `
                -Uri "http://127.0.0.1:$port/api/v1/replays/$jobId" `
                -TimeoutSec 10
        } while ($terminalStatuses -notcontains [string]$jobResponse.status -and [DateTime]::UtcNow -lt $jobDeadline)
        if ([string]$jobResponse.status -ne 'succeeded') {
            throw "Packaged API smoke job did not succeed: $($jobResponse.status)"
        }
        $logResponse = Invoke-RestMethod `
            -Uri "http://127.0.0.1:$port/api/v1/replays/$jobId/logs?offset=0&limit=65536" `
            -TimeoutSec 10
        if (-not ([string]$logResponse.text).Contains('UNICODE_PIPE_OK')) {
            throw "Packaged API smoke log does not contain the Unicode pipe marker"
        }
        $stopResult = Invoke-PackagedProcess -Executable $apiExe -Arguments @("stop", "--config", $apiConfigPath) -StandardInput $null
        if ($stopResult.ExitCode -ne 0) { throw "Packaged RpaApi stop failed: $($stopResult.Stderr)" }
        $apiStarted = $false
        if (Test-Path -LiteralPath (Join-Path $extractRoot 'var\rpa_api-verify\api.instance.json')) {
            throw "API instance file remains after stop"
        }
    }
    Write-Host "Package verification passed: $zipPath"
} finally {
    if ($apiStarted -and $apiExe -and $apiConfigPath) {
        try { [void](Invoke-PackagedProcess -Executable $apiExe -Arguments @("stop", "--config", $apiConfigPath) -StandardInput $null -TimeoutSeconds 15) } catch { }
    }
    $env:PATH = $originalPath
    if (Test-Path -LiteralPath $extractRoot) {
        Remove-Item -LiteralPath $extractRoot -Recurse -Force
    }
}

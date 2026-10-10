[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Destination = '\\InputName\docker\anitrack'
)

$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)
function Get-ContentHash([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash($stream)) }
    finally { $stream.Dispose(); $sha.Dispose() }
}
$sourceRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$targetRoot = [IO.Path]::GetFullPath($Destination).TrimEnd('\', '/')
if ($targetRoot -eq $sourceRoot -or $targetRoot.StartsWith($sourceRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Run upload-nas.bat from your LOCAL project scripts folder, not from the NAS share. On the NAS, use: sudo sh scripts/deploy-nas.sh'
}
if (-not (Test-Path -LiteralPath (Join-Path $sourceRoot '.git'))) {
    throw "This folder is not the source Git repository: $sourceRoot. Run upload-nas.bat from your LOCAL project scripts folder. NAS deployment copies do not include .git."
}
Get-Command git -ErrorAction Stop | Out-Null
$paths = @('.dockerignore', '.env.example', '.gitattributes', '.gitignore', 'AGENTS.md',
    'Dockerfile', 'compose.yml', 'README.md', 'backend', 'frontend', 'resolver', 'scripts', 'docs', 'upscaler')
$files = @(& git -C $sourceRoot -c core.quotepath=false ls-files --cached --others --exclude-standard -- @paths |
    Sort-Object -Unique | Where-Object {
        $_ -notmatch '(^|/)(data|config|node_modules|dist|build|test-results|playwright-report|__pycache__)/' -and
        $_ -notmatch '(^|/)\.env($|\.(?!example$))' -and
        $_ -notmatch '(?i)(\.(db(-.*)?|sqlite3?(-.*)?|token|log|exe|pyc)$|(^|/)secret\.key$)' -and
        (Test-Path -LiteralPath (Join-Path $sourceRoot $_) -PathType Leaf)
    })
if ($LASTEXITCODE -ne 0) { throw 'Cannot read the Git file list.' }
if ($files.Count -eq 0) { throw 'No deployment files were found.' }
if (-not $PSCmdlet.ShouldProcess($targetRoot, "Upload $($files.Count) AniTrack source files (preserve NAS settings and data)")) { return }
$shareParent = Split-Path -Parent $targetRoot
if (-not (Test-Path -LiteralPath $shareParent -PathType Container)) {
    throw "Cannot access $shareParent. Open the NAS share in File Explorer and sign in first."
}
New-Item -ItemType Directory -Path $targetRoot -Force | Out-Null
$copied = 0
foreach ($relative in $files) {
    $source = Get-Item -LiteralPath (Join-Path $sourceRoot $relative)
    if ($source.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Symlink is not supported: $relative" }
    $target = [IO.Path]::GetFullPath((Join-Path $targetRoot $relative))
    if (-not $target.StartsWith($targetRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Invalid upload path: $relative"
    }
    $hash = Get-ContentHash $source.FullName
    if ((Test-Path -LiteralPath $target -PathType Leaf) -and (Get-ContentHash $target) -eq $hash) { continue }
    New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
    $temporary = $target + '.upload-' + [Guid]::NewGuid().ToString('N')
    try {
        Copy-Item -LiteralPath $source.FullName -Destination $temporary
        if ((Get-ContentHash $temporary) -ne $hash) { throw "Upload verification failed: $relative" }
        Move-Item -LiteralPath $temporary -Destination $target -Force
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
    $copied++
}
Write-Host "Uploaded $copied changed files to $targetRoot. NAS settings and data were preserved."
Write-Host 'On the NAS, run: cd /volume1/docker/anitrack && sudo sh scripts/deploy-nas.sh'

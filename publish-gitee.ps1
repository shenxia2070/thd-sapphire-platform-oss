#Requires -Version 7.0
param(
    [switch]$Configure,
    [switch]$Publish
)

$ErrorActionPreference = 'Stop'
if ($Configure -and $Publish) { throw 'Configure and Publish are separate commands.' }

$owner = 'bigfnsiz'
$repository = 'thd-sapphire-releases'
$api = "https://gitee.com/api/v5/repos/$owner/$repository"
$tokenPath = Join-Path $env:LOCALAPPDATA 'THDSapphire/gitee-release-token.xml'

if ($Configure) {
    $token = Read-Host 'Gitee personal access token (projects permission)' -AsSecureString
    if (!$token.Length) { throw 'No token was entered.' }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $tokenPath) | Out-Null
    $token | Export-Clixml -LiteralPath $tokenPath
    'Gitee publishing token saved for the current Windows user.'
    return
}

$output = Join-Path $PSScriptRoot 'releases'
$manifest = Get-Content -Raw -LiteralPath (Join-Path $output 'update-manifest.json') | ConvertFrom-Json
if ($manifest.version -notmatch '^[0-9]{1,6}(\.[0-9]{1,6}){2}$') {
    throw 'The update manifest does not contain a supported version.'
}
$tag = 'v' + $manifest.version
$names = 'SapphirePortable.zip','SapphireSource.zip','update-manifest.json'
$files = foreach ($name in $names) {
    $file = Get-Item -LiteralPath (Join-Path $output $name)
    if ($file.PSIsContainer -or !$file.Length -or $file.Length -gt 100000000) {
        throw "Invalid or oversized Gitee attachment: $name"
    }
    $file
}
$portable = $files[0]
$digest = (Get-FileHash -LiteralPath $portable.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
if ($portable.Length -ne $manifest.size -or $digest -ne $manifest.sha256) {
    throw 'The portable ZIP does not match update-manifest.json. Rebuild before publishing.'
}
$source = [IO.Compression.ZipFile]::OpenRead($files[1].FullName)
try {
    $versionEntry = $source.GetEntry('client_update.py')
    if (!$versionEntry) { throw 'Missing client source in SapphireSource.zip.' }
    $reader = [IO.StreamReader]::new($versionEntry.Open())
    try {
        if ($reader.ReadToEnd() -notmatch ('(?m)^VERSION\s*=\s*"' + [regex]::Escape($manifest.version) + '"\s*$')) {
            throw 'The source ZIP does not match the release version. Rebuild it before publishing.'
        }
    } finally {
        $reader.Dispose()
    }
} finally {
    $source.Dispose()
}

"Validated $owner/$repository $tag ($digest)"
$files | Select-Object Name,Length | Format-Table -AutoSize
if (!$Publish) { return }

if (!$env:GITEE_ACCESS_TOKEN -and !(Test-Path -LiteralPath $tokenPath)) {
    throw 'Configure a Gitee personal access token with .\publish-gitee.ps1 -Configure first.'
}
$tokenValue = $env:GITEE_ACCESS_TOKEN
if (!$tokenValue) {
    $savedToken = Import-Clixml -LiteralPath $tokenPath
    $tokenValue = [System.Net.NetworkCredential]::new('', $savedToken).Password
}
$headers = @{ Authorization = "Bearer $tokenValue"; Accept = 'application/json' }
$versions = Invoke-RestMethod -Uri "$api/releases?per_page=100" -Headers $headers -TimeoutSec 30
$release = $versions | Where-Object tag_name -eq $tag | Select-Object -First 1
if (!$release) {
    $notes = "Windows x64. Download SapphirePortable.zip, extract it, and run Sapphire.exe.`n`n" +
        "The corresponding source and build scripts are in SapphireSource.zip.`n`n" +
        "SapphirePortable.zip SHA-256: $digest"
    $fields = @{
        access_token = $tokenValue
        tag_name = $tag
        name = "蓝宝石联机平台 $tag"
        body = $notes
        target_commitish = 'master'
        prerelease = 'false'
    }
    $release = Invoke-RestMethod -Uri "$api/releases" -Method Post -Form $fields -TimeoutSec 40
}
if ($release.tag_name -ne $tag -or !$release.id) { throw 'Unexpected Gitee release response.' }
$attachmentApi = "$api/releases/$($release.id)/attach_files"
$attached = Invoke-RestMethod -Uri $attachmentApi -Headers $headers -TimeoutSec 30
foreach ($file in $files) {
    $existing = $attached | Where-Object name -eq $file.Name | Select-Object -First 1
    if ($existing) {
        if ($existing.size -and [long]$existing.size -ne $file.Length) {
            throw "An attachment with different contents already exists: $($file.Name)"
        }
        "Already attached: $($file.Name)"
        continue
    }
    $result = Invoke-RestMethod -Uri $attachmentApi -Method Post -Form @{
        access_token = $tokenValue
        file = $file
    } -TimeoutSec 300
    if ($result.name -ne $file.Name) { throw "Could not verify Gitee attachment: $($file.Name)" }
    "Attached: $($file.Name)"
}
$confirmed = Invoke-RestMethod -Uri $attachmentApi -Headers $headers -TimeoutSec 30
foreach ($name in $names) {
    if (!($confirmed | Where-Object name -eq $name)) { throw "Release is missing $name." }
}
"https://gitee.com/$owner/$repository/releases/$tag"

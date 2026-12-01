param(
    [string]$UpdateManifestUrl,
    [string[]]$UpdateMirrorUrls,
    [string]$PublicRelayEndpoint,
    [string]$OutputDirectory,
    [ValidatePattern('^[a-fA-F0-9]{40}$')][string]$SigningThumbprint,
    [string]$SignToolPath,
    [string]$TimestampUrl
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$replaceRoot = !$PSBoundParameters.ContainsKey('OutputDirectory')
if ($replaceRoot) { $OutputDirectory = 'releases' }
$OutputDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
if ($SigningThumbprint) {
    if (!$SignToolPath) { $SignToolPath = (Get-Command signtool.exe -ErrorAction Stop).Source }
    $certificate = Get-Item -LiteralPath "Cert:\CurrentUser\My\$SigningThumbprint" -ErrorAction Stop
    if (!$certificate.HasPrivateKey -or $certificate.NotAfter -le (Get-Date)) {
        throw 'The signing certificate must be valid and have an accessible private key.'
    }
    if (!$TimestampUrl -or $TimestampUrl -notmatch '^https://') {
        throw 'Provide the code-signing provider HTTPS RFC 3161 timestamp URL.'
    }
}
if (!(Test-Path .venv/Scripts/python.exe)) {
    python -m venv .venv
    if ($LASTEXITCODE) { throw 'Unable to create the build environment.' }
}
$python = '.venv/Scripts/python.exe'
& $python -m pip install -r requirements-build.txt
if ($LASTEXITCODE) { throw 'Unable to install the build dependencies.' }
$toolDir = Join-Path $PSScriptRoot '.build/depotdownloader'
$toolZip = Join-Path $PSScriptRoot '.build/depotdownloader.zip'
New-Item -ItemType Directory -Path (Split-Path -Parent $toolZip) -Force | Out-Null
$channelFile = Join-Path $PSScriptRoot 'update-channel.txt'
if (!$PSBoundParameters.ContainsKey('UpdateManifestUrl') -and (Test-Path -LiteralPath $channelFile)) {
    $UpdateManifestUrl = (Get-Content -Raw -LiteralPath $channelFile).Trim()
}
if ($UpdateManifestUrl) {
    & $python -c 'from client_update import https_url; import sys; https_url(sys.argv[1])' $UpdateManifestUrl
    if ($LASTEXITCODE) { throw 'UpdateManifestUrl must be a valid HTTPS URL.' }
}
$bundledChannel = Join-Path $PSScriptRoot '.build/update-channel.txt'
[System.IO.File]::WriteAllText($bundledChannel, $UpdateManifestUrl)
$bundledRelay = Join-Path $PSScriptRoot '.build/public-relay.txt'
if ($PublicRelayEndpoint) {
    & $python -c 'from relay import validate_endpoint; import sys; validate_endpoint(sys.argv[1])' $PublicRelayEndpoint
    if ($LASTEXITCODE) { throw 'PublicRelayEndpoint must be a secure WebSocket address.' }
}
[System.IO.File]::WriteAllText($bundledRelay, $PublicRelayEndpoint)
if (!(Test-Path -LiteralPath $toolZip)) {
    $toolUrl = 'https://github.com/SteamRE/DepotDownloader/releases/download/DepotDownloader_3.4.0/DepotDownloader-windows-x64.zip'
    Invoke-WebRequest $toolUrl -OutFile $toolZip -TimeoutSec 60
}
$toolHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $toolZip).Hash
if ($toolHash -ne '41C9E9F0DF54B3AD02E67A11726756E5C73283BD7C2E1B04ACFA5AE4C2ED3767') {
    throw 'DepotDownloader archive hash mismatch.'
}
Expand-Archive -LiteralPath $toolZip -DestinationPath $toolDir -Force
$depotExe = Join-Path $toolDir 'DepotDownloader.exe'
$depotLicense = Join-Path $toolDir 'LICENSE'
$dotaRoot = & $python -c 'from dota import find_dota; print(find_dota() or "")'
if ($LASTEXITCODE -or !$dotaRoot) { throw 'Dota 2 is required to compile the waiting screen.' }
& (Join-Path $PSScriptRoot 'compile-waiting-ui.ps1') -DotaRoot $dotaRoot
$waitingUi = Join-Path $PSScriptRoot '.build/waiting_ui'
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --name Sapphire --icon (Join-Path $PSScriptRoot "assets/thd-icon.ico") --add-data (Join-Path $PSScriptRoot "assets/thd-icon.ico:assets") --add-data (Join-Path $PSScriptRoot "listen_room.lua:.") --add-data (Join-Path $PSScriptRoot "apply-update.ps1:.") --add-data "${depotExe}:tools" --add-data "${depotLicense}:licenses/depotdownloader" --add-data "${waitingUi}:waiting_ui" --add-data "${bundledChannel}:." --add-data "${bundledRelay}:." --workpath .build --specpath .build --distpath $OutputDirectory client.py
if ($LASTEXITCODE) { throw 'Client build failed.' }
$clientExe = Join-Path $OutputDirectory 'Sapphire.exe'
$setupExe = Join-Path $OutputDirectory 'SapphireSetup.exe'
if ($SigningThumbprint) {
    & $SignToolPath sign /sha1 $SigningThumbprint /fd SHA256 /tr $TimestampUrl /td SHA256 $clientExe
    if ($LASTEXITCODE) { throw 'Windows code signing failed.' }
}
Copy-Item -LiteralPath $clientExe -Destination $setupExe -Force
if ($SigningThumbprint) {
    foreach ($executable in $clientExe, $setupExe) {
        & $SignToolPath verify /pa /tw $executable
        if ($LASTEXITCODE) { throw "Windows signature verification failed for $executable." }
        $signature = Get-AuthenticodeSignature -LiteralPath $executable
        if ($signature.Status -ne 'Valid' -or !$signature.TimeStamperCertificate -or
                $signature.SignerCertificate.Thumbprint -ne $SigningThumbprint) {
            throw "Expected publisher signature and timestamp were not found on $executable."
        }
    }
}
Compress-Archive -LiteralPath $clientExe -DestinationPath (Join-Path $OutputDirectory 'SapphirePortable.zip') -Force
if ($replaceRoot) {
    $rootExe = Join-Path $PSScriptRoot 'Sapphire.exe'
    try {
        Copy-Item -LiteralPath $clientExe -Destination $rootExe -Force
    } catch [System.IO.IOException] {
        # Windows can rename a running executable even when it refuses to overwrite it.
        $tag = [Guid]::NewGuid().ToString('N')
        $previous = Join-Path $PSScriptRoot ".build/Sapphire-previous-$tag.exe"
        $pending = Join-Path $PSScriptRoot ".build/Sapphire-pending-$tag.exe"
        Copy-Item -LiteralPath $clientExe -Destination $pending
        [System.IO.File]::Move($rootExe, $previous)
        try {
            [System.IO.File]::Move($pending, $rootExe)
        } catch {
            [System.IO.File]::Move($previous, $rootExe)
            throw
        }
    }
}
& $python -c 'import sys; from client_update import write_manifest; write_manifest(sys.argv[1], sys.argv[3:], channel_file=sys.argv[2])' $OutputDirectory $bundledChannel @UpdateMirrorUrls
if ($LASTEXITCODE) { throw 'Update manifest generation failed.' }
Get-FileHash -Algorithm SHA256 -LiteralPath $setupExe


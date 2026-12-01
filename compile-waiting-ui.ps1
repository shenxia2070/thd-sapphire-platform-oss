param([Parameter(Mandatory=$true)][string]$DotaRoot)
$ErrorActionPreference = 'Stop'
$game = Join-Path $DotaRoot 'game'
$content = Join-Path $DotaRoot 'content/dota_addons/thd_public'
$compiled = Join-Path $game 'dota_addons/thd_public'
$compiler = Join-Path $game 'bin/win64/resourcecompiler.exe'
$files = [ordered]@{
    'panorama/styles/custom_game/thd_sapphire_waiting.css' = 'panorama/styles/custom_game/thd_sapphire_waiting.vcss_c'
    'panorama/scripts/custom_game/thd_sapphire_waiting.js' = 'panorama/scripts/custom_game/thd_sapphire_waiting.vjs_c'
    'panorama/layout/custom_game/thd_team_select.xml' = 'panorama/layout/custom_game/thd_team_select.vxml_c'
}
$sources = @($files.Keys | ForEach-Object { Join-Path $content $_ })
Push-Location -LiteralPath (Split-Path -Parent $compiler)
try {
    & $compiler -nop4 -game (Join-Path $game 'dota') -i @sources
    if ($LASTEXITCODE) { throw 'Panorama compilation failed.' }
} finally {
    Pop-Location
}
foreach ($resource in $files.Values) {
    $target = Join-Path $PSScriptRoot ".build/waiting_ui/$resource"
    New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $compiled $resource) -Destination $target -Force
}

$ErrorActionPreference = 'Stop'
$binary = $env:SAPPHIRE_UPDATE_BINARY
$stage = $env:SAPPHIRE_UPDATE_STAGE
$clientPid = [int]$env:SAPPHIRE_UPDATE_PID
Remove-Item Env:SAPPHIRE_UPDATE_BINARY, Env:SAPPHIRE_UPDATE_PID
$pending = Join-Path $stage 'pending.exe'
$backup = Join-Path $stage 'previous.exe'
$ready = Join-Path $stage 'ready'
$commit = Join-Path $stage 'commit'
$started = Join-Path $stage 'started'
$replaced = $false

function Show-UpdateError($message) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show($message, '蓝宝石客户端更新')
}

try {
    $client = Get-Process -Id $clientPid -ErrorAction Stop
    [IO.File]::WriteAllText($ready, '')
    if (!$client.WaitForExit(30000) -or !(Test-Path -LiteralPath $commit)) { return }

    # The PyInstaller bootloader can keep the old executable open briefly after Python exits.
    $deadline = [DateTime]::UtcNow.AddSeconds(12)
    while (!$replaced) {
        try {
            [IO.File]::Replace($pending, $binary, $backup)
            $replaced = $true
        } catch {
            if ([DateTime]::UtcNow -ge $deadline -or (Test-Path -LiteralPath $backup)) { throw }
            Start-Sleep -Milliseconds 200
        }
    }

    $newClient = Start-Process -FilePath $binary -WorkingDirectory ([IO.Path]::GetDirectoryName($binary)) -PassThru
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while (!(Test-Path -LiteralPath $started)) {
        if ($newClient.WaitForExit(250)) { throw '新版客户端在打开窗口之前退出。' }
        if ([DateTime]::UtcNow -ge $deadline) {
            Show-UpdateError "新版已启动，暂时无法确认窗口已打开。旧版备份位于 $backup"
            return
        }
    }
    Remove-Item -LiteralPath $backup -ErrorAction SilentlyContinue
} catch {
    $reason = $_.Exception.Message
    Remove-Item Env:SAPPHIRE_UPDATE_STAGE
    try {
        if ($replaced -or (Test-Path -LiteralPath $backup)) {
            if (Test-Path -LiteralPath $binary) {
                $failed = Join-Path $stage 'failed.exe'
                [IO.File]::Replace($backup, $binary, $failed)
                Remove-Item -LiteralPath $failed -ErrorAction SilentlyContinue
            } else {
                [IO.File]::Move($backup, $binary)
            }
        }
        Start-Process -FilePath $binary -WorkingDirectory ([IO.Path]::GetDirectoryName($binary))
        Show-UpdateError "自动更新失败，已重新打开上一版客户端。`n$reason"
    } catch {
        Show-UpdateError "自动更新失败。请重新打开蓝宝石客户端。`n$($_.Exception.Message)"
    }
} finally {
    foreach ($file in @($pending, $ready, $commit, $started)) {
        Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue
    }
    if (!(Test-Path -LiteralPath $backup)) {
        Remove-Item -LiteralPath $stage -ErrorAction SilentlyContinue
    }
}

# One-time setup of the daily Gate Pass backup. Runs inside the downloaded
# GatePass-Backup-Setup.cmd; the app fills in its own address.
$ErrorActionPreference = 'Stop'
$site = '__SITE__'
$taskName = 'Gate Pass Daily Backup'

function Test-Administrator {
  $me = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
  $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Not `exit`: that would also skip the pause at the end of the .cmd file.
function Invoke-Setup {
  if (-not (Test-Administrator)) {
    Write-Host 'Windows will now ask for permission. Choose Yes. Setup continues in a new window.'
    Start-Process -FilePath $env:SETUP_FILE -Verb RunAs
    return
  }

  Write-Host ''
  Write-Host '  GATE PASS DAILY BACKUP - SETUP'
  Write-Host "  Site: $site"
  Write-Host ''

  if ((Get-TimeZone).BaseUtcOffset.TotalMinutes -ne 330) {
    Write-Host '  This computer is not set to India time, so 11:59 PM would be wrong.' -ForegroundColor Yellow
    Write-Host '  Change it in Settings > Time & language > Date & time, then run this again.'
    return
  }

  # --- Folder ---------------------------------------------------------------
  $drive = if (Get-PSDrive -Name D -PSProvider FileSystem -ErrorAction SilentlyContinue |
      Where-Object { ([IO.DriveInfo]'D:').DriveType -eq 'Fixed' }) { 'D:' } else { 'C:' }
  $default = "$drive\Gate Pass Backup"
  $folder = (Read-Host "  Folder for the backups (press Enter for $default)").Trim().Trim('"')
  if (-not $folder) { $folder = $default }
  if ($folder -notmatch '^[A-Za-z]:\\[^\\]') { throw 'Give a full folder path on this computer, such as D:\Gate Pass Backup.' }
  $folder = [IO.Path]::GetFullPath($folder).TrimEnd('\')
  $program = Join-Path $folder 'Program'
  # Only administrators can open the folder afterwards, so never take over one
  # that is already used for something else.
  if ((Test-Path -LiteralPath $folder) -and -not (Test-Path -LiteralPath (Join-Path $program 'backup.ps1')) -and
      (Get-ChildItem -LiteralPath $folder -Force | Select-Object -First 1)) {
    throw "$folder already has other files in it. Choose a new folder."
  }

  $oldSettings = Join-Path $program 'settings.json'
  if ((Test-Path -LiteralPath $oldSettings) -and ([IO.File]::ReadAllText($oldSettings) | ConvertFrom-Json).app -ne 'GatePass') {
    throw "$folder belongs to the backup of another app. Choose a new folder."
  }

  $second = (Read-Host '  Second folder for a copy, such as a USB drive (press Enter to skip)').Trim().Trim('"')
  if ($second -and -not (Test-Path -LiteralPath $second -PathType Container)) { throw "$second was not found." }

  # --- Key ------------------------------------------------------------------
  $key = (Read-Host '  Paste the backup key from the Gate Pass admin panel (right-click to paste)').Trim()
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  Write-Host '  Checking the key...'
  try {
    $web = New-Object Net.WebClient
    $web.Headers.Add('Authorization', "Bearer $key")
    [void]$web.DownloadString("$site/api/backup")
  } catch {
    $response = $_.Exception.GetBaseException().Response
    if ($response -and [int]$response.StatusCode -eq 401) { throw 'The site refused this key. It must be the Gate Pass key, not the Outpass one. Create a new one on the Backup page and try again.' }
    throw "The site could not be reached: $($_.Exception.GetBaseException().Message)"
  }

  # --- Files ----------------------------------------------------------------
  [void](New-Item -ItemType Directory -Force -Path $program)
  # SYSTEM and Administrators only: the files hold phone numbers and photos.
  & icacls.exe $folder /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'The folder could not be protected.' }
  # Each JSON file holds everything so far, so let Windows store them compressed.
  # They open as usual. A drive that can't do this simply uses more space.
  & compact.exe /c $folder | Out-Null

  $text = [IO.File]::ReadAllText($env:SETUP_FILE)
  $marker = '#---' + 'PROGRAM---'
  $code = $text.Substring($text.IndexOf($marker) + $marker.Length).TrimStart()
  $scriptPath = Join-Path $program 'backup.ps1'
  [IO.File]::WriteAllText($scriptPath, $code)

  Add-Type -AssemblyName System.Security
  $secret = [Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($key), $null, 'LocalMachine')
  [IO.File]::WriteAllBytes((Join-Path $program 'key.dat'), $secret)
  $settings = @{ app = 'GatePass'; site = $site; secondFolder = $second } | ConvertTo-Json
  [IO.File]::WriteAllText((Join-Path $program 'settings.json'), $settings)
  [IO.File]::WriteAllText((Join-Path $folder 'Back Up Now.cmd'),
    "@echo off`r`necho Right-click this file and choose Run as administrator.`r`necho now> `"%~dp0Program\run-now`"`r`nschtasks /run /tn `"$taskName`"`r`necho The backup has started. See Program\backup.log for the result.`r`npause`r`n")

  # --- Schedule -------------------------------------------------------------
  $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$scriptPath`""
  # The hourly run does nothing unless the last 11:59 PM backup is missing.
  $triggers = @(
    (New-ScheduledTaskTrigger -Daily -At '23:59'),
    (New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(40) -RepetitionInterval (New-TimeSpan -Hours 1))
  )
  $options = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3)
  $who = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
  [void](Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $options -Principal $who -Force -ErrorAction Stop -Description 'Saves the Gate Pass data and photos every night at 11:59 PM.')

  # --- First backup ---------------------------------------------------------
  Write-Host '  Saving the first backup. This can take a few minutes...'
  $runNow = Join-Path $program 'run-now'
  $log = Join-Path $program 'backup.log'
  $began = Get-Date
  [IO.File]::WriteAllText($runNow, 'now')
  Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
  do {
    Start-Sleep -Seconds 2
    $last = if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Tail 1 } else { '' }
    $finished = $last -match ' (SAVED|FAILED) ' -and (Get-Item -LiteralPath $log).LastWriteTime -gt $began
  } until ($finished -or (Get-Date) -gt $began.AddMinutes(30))

  Write-Host ''
  if ($finished -and $last -match ' SAVED ') {
    Write-Host "  DONE. $last" -ForegroundColor Green
    Write-Host "  Files are in $folder. A new one is saved every night at 11:59 PM."
    Write-Host '  Delete this setup file now; it is no longer needed.'
  } elseif ($finished) {
    Write-Host "  The first backup did not work: $last" -ForegroundColor Red
    Write-Host '  The schedule is set, and it tries again every hour.'
  } else {
    Write-Host "  The first backup is still running. Look at $log later." -ForegroundColor Yellow
  }
}

try { Invoke-Setup } catch { Write-Host ''; Write-Host "  SETUP STOPPED: $($_.Exception.Message)" -ForegroundColor Red }
return

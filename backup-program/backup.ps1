# Saves the Gate Pass app's data as an Excel file, a JSON file and photos.
# Windows Task Scheduler runs it at 11:59 PM, and every hour in case that run
# was missed. It needs nothing installed: only the PowerShell 5.1 that comes
# with Windows. The Outpass backup is a separate copy in its own folder.
#
#   <folder>\GatePass_2026-12-29.xlsx   for reading, with all the data so far
#   <folder>\GatePass_2026-12-29.json   the same data as full records, for
#                                       putting back into a database
#   <folder>\Photos\2026-12             each visitor's photo, saved once
#   <folder>\Program\data               the visits so far, so that each night
#                                       only the changes have to be fetched
#   <folder>\Program\backup.log         what happened
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$program = Split-Path -Parent $MyInvocation.MyCommand.Path
$folder = Split-Path -Parent $program
$data = Join-Path $program 'data'
$logFile = Join-Path $program 'backup.log'
$stateFile = Join-Path $program 'state.json'
$runNowFile = Join-Path $program 'run-now'
$utf8 = New-Object Text.UTF8Encoding $false

function Write-Log([string]$message) {
  [IO.File]::AppendAllText($logFile, "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $message`r`n", $utf8)
}

# Anything that goes wrong before the backup itself starts.
trap { Write-Log "FAILED $($_.Exception.Message)"; exit 1 }

# --- Is a backup due? --------------------------------------------------------
$started = Get-Date
# How many rows (Excel) and records (JSON) of each kept sheet the last files held.
$state = @{ lastGood = $null; coveredTo = ''; counts = @{}; records = @{} }
if (Test-Path -LiteralPath $stateFile) {
  try {
    $saved = [IO.File]::ReadAllText($stateFile) | ConvertFrom-Json
    $state = @{ lastGood = $saved.lastGood; coveredTo = $saved.coveredTo; counts = @{}; records = @{} }
    foreach ($kind in 'counts', 'records') {
      foreach ($count in $saved.$kind.PSObject.Properties) { $state[$kind][$count.Name] = $count.Value }
    }
  } catch { Write-Log 'NOTE state.json could not be read (perhaps after a power cut), so everything is fetched again' }
}
$forced = Test-Path -LiteralPath $runNowFile
$due = $started.Date.AddHours(23).AddMinutes(59)
if ($started -lt $due) { $due = $due.AddDays(-1) }
if (-not $forced -and $state.lastGood -and
    [DateTime]::ParseExact($state.lastGood, 's', [Globalization.CultureInfo]::InvariantCulture) -ge $due) { exit 0 }
# A late run is for the night it missed, so it carries that day's date.
$day = if ($forced -or -not $state.lastGood) { $started } else { $due }

# --- Talking to the site ------------------------------------------------------
Add-Type -AssemblyName System.Security, System.IO.Compression, System.IO.Compression.FileSystem, System.Runtime.Serialization
$settings = [IO.File]::ReadAllText((Join-Path $program 'settings.json')) | ConvertFrom-Json
$key = [Text.Encoding]::UTF8.GetString([Security.Cryptography.ProtectedData]::Unprotect(
    [IO.File]::ReadAllBytes((Join-Path $program 'key.dat')), $null, 'LocalMachine'))
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

# With $photoFile, saves the reply there instead; $false if there is no such photo.
function Invoke-Site([string]$query, $body, [int]$tries = 5, [string]$photoFile = '') {
  for ($try = 1; ; $try++) {
    $web = New-Object Net.WebClient
    $web.Encoding = $utf8
    $web.Headers.Add('Authorization', "Bearer $key")
    try {
      if ($photoFile) {
        $bytes = $web.DownloadData("$($settings.site)/api/backup$query")
        # Anything but a JPEG or PNG is a message from a firewall, not the photo.
        if ($bytes.Length -lt 4 -or -not (($bytes[0] -eq 0xFF -and $bytes[1] -eq 0xD8) -or ($bytes[0] -eq 0x89 -and $bytes[1] -eq 0x50))) { throw 'The reply was not a photo.' }
        # Renamed only once complete, so a power cut can't leave half a photo.
        [IO.File]::WriteAllBytes("$photoFile.new", $bytes)
        Move-Item -LiteralPath "$photoFile.new" -Destination $photoFile -Force
        return $true
      }
      if ($null -eq $body) { $reply = $web.DownloadString("$($settings.site)/api/backup$query") }
      else {
        $web.Headers.Add('Content-Type', 'application/json; charset=utf-8')
        $reply = $web.UploadString("$($settings.site)/api/backup", ($body | ConvertTo-Json -Compress))
      }
      return $reply | ConvertFrom-Json
    } catch {
      $cause = $_.Exception.GetBaseException()
      $response = if ($cause -is [Net.WebException]) { $cause.Response } else { $null }
      $code = if ($response) { [int]$response.StatusCode } else { 0 }
      if ($photoFile -and $code -eq 404) { return $false }
      if ($code -eq 401) { throw 'The site refused the backup key. Create a new key in the admin panel and run setup again.' }
      if ($try -ge $tries) { throw "The site did not answer properly: $($cause.Message)" }
      Start-Sleep -Seconds (5 * $try * $try)
    } finally { $web.Dispose() }
  }
}

# --- Writing Excel ------------------------------------------------------------
$main = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
$rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
$pkg = 'http://schemas.openxmlformats.org/package/2006'

function Add-Part($zip, [string]$name, [string]$content) {
  $writer = New-Object IO.StreamWriter ($zip.CreateEntry($name).Open()), $utf8
  try { $writer.Write('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + $content) } finally { $writer.Dispose() }
}

function Add-Sheet($zip, [int]$number, $columns, $rows) {
  $writer = New-Object IO.StreamWriter ($zip.CreateEntry("xl/worksheets/sheet$number.xml").Open()), $utf8
  try {
    $writer.Write('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>')
    $writer.Write("<worksheet xmlns=`"$main`"><sheetViews><sheetView workbookViewId=`"0`"><pane ySplit=`"1`" topLeftCell=`"A2`" activePane=`"bottomLeft`" state=`"frozen`"/></sheetView></sheetViews>")
    $writer.Write("<cols><col min=`"1`" max=`"$($columns.Count)`" width=`"20`" customWidth=`"1`"/></cols><sheetData>")
    $line = New-Object Text.StringBuilder
    [void]$line.Append('<row>')
    foreach ($name in $columns) { [void]$line.Append('<c s="1" t="inlineStr"><is><t>').Append([Security.SecurityElement]::Escape($name)).Append('</t></is></c>') }
    $writer.Write($line.Append('</row>').ToString())
    foreach ($row in $rows) {
      [void]$line.Clear().Append('<row>')
      foreach ($cell in $row) {
        if ($cell) { [void]$line.Append('<c t="inlineStr"><is><t xml:space="preserve">').Append([Security.SecurityElement]::Escape($cell)).Append('</t></is></c>') }
        else { [void]$line.Append('<c/>') }
      }
      $writer.Write($line.Append('</row>').ToString())
    }
    $writer.Write('</sheetData></worksheet>')
  } finally { $writer.Dispose() }
}

function Save-Workbook([string]$path, $sheets) {
  if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
  $zip = [IO.Compression.ZipFile]::Open($path, 'Create')
  try {
    $types = ''; $list = ''; $links = ''
    for ($i = 1; $i -le $sheets.Count; $i++) {
      $types += "<Override PartName=`"/xl/worksheets/sheet$i.xml`" ContentType=`"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml`"/>"
      $list += "<sheet name=`"$($sheets[$i - 1].title)`" sheetId=`"$i`" r:id=`"rId$i`"/>"
      $links += "<Relationship Id=`"rId$i`" Type=`"$rel/worksheet`" Target=`"worksheets/sheet$i.xml`"/>"
    }
    Add-Part $zip '[Content_Types].xml' "<Types xmlns=`"$pkg/content-types`"><Default Extension=`"rels`" ContentType=`"application/vnd.openxmlformats-package.relationships+xml`"/><Default Extension=`"xml`" ContentType=`"application/xml`"/><Override PartName=`"/xl/workbook.xml`" ContentType=`"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml`"/><Override PartName=`"/xl/styles.xml`" ContentType=`"application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml`"/>$types</Types>"
    Add-Part $zip '_rels/.rels' "<Relationships xmlns=`"$pkg/relationships`"><Relationship Id=`"rId1`" Type=`"$rel/officeDocument`" Target=`"xl/workbook.xml`"/></Relationships>"
    Add-Part $zip 'xl/workbook.xml' "<workbook xmlns=`"$main`" xmlns:r=`"$rel`"><sheets>$list</sheets></workbook>"
    Add-Part $zip 'xl/_rels/workbook.xml.rels' "<Relationships xmlns=`"$pkg/relationships`">$links<Relationship Id=`"rIdStyles`" Type=`"$rel/styles`" Target=`"styles.xml`"/></Relationships>"
    Add-Part $zip 'xl/styles.xml' "<styleSheet xmlns=`"$main`"><fonts count=`"2`"><font><sz val=`"11`"/><name val=`"Calibri`"/></font><font><b/><sz val=`"11`"/><name val=`"Calibri`"/></font></fonts><fills count=`"2`"><fill><patternFill patternType=`"none`"/></fill><fill><patternFill patternType=`"gray125`"/></fill></fills><borders count=`"1`"><border/></borders><cellStyleXfs count=`"1`"><xf/></cellStyleXfs><cellXfs count=`"2`"><xf fontId=`"0`"/><xf fontId=`"1`" applyFont=`"1`"/></cellXfs></styleSheet>"
    for ($i = 1; $i -le $sheets.Count; $i++) { Add-Sheet $zip $i $sheets[$i - 1].columns $sheets[$i - 1].rows }
  } finally { $zip.Dispose() }
}

# Opens the finished file again and counts its rows, so a damaged file is never
# reported as a good backup.
function Test-Workbook([string]$path, $sheets) {
  $zip = [IO.Compression.ZipFile]::OpenRead($path)
  try {
    for ($i = 1; $i -le $sheets.Count; $i++) {
      $reader = [Xml.XmlReader]::Create($zip.GetEntry("xl/worksheets/sheet$i.xml").Open())
      $count = 0
      try { while ($reader.Read()) { if ($reader.NodeType -eq 'Element' -and $reader.LocalName -eq 'row') { $count++ } } } finally { $reader.Dispose() }
      if ($count -ne $sheets[$i - 1].rows.Count + 1) { throw "The saved file is damaged ($($sheets[$i - 1].title))." }
    }
  } finally { $zip.Dispose() }
}

# --- Writing JSON -------------------------------------------------------------
# One list per sheet, one record per line. The records come from the site as
# finished JSON, so they are written as they are.
function Save-Json([string]$path, $sheets, [string]$coveredTo) {
  $writer = New-Object IO.StreamWriter $path, $false, $utf8
  try {
    $writer.Write("{`n`"app`": `"Gate Pass`",`n`"savedAt`": `"$($started.ToString('yyyy-MM-ddTHH:mm:sszzz'))`",`n`"coveredTo`": `"$coveredTo`"")
    foreach ($sheet in $sheets) {
      $writer.Write(",`n`"$($sheet.name)`": [")
      $between = "`n"
      foreach ($record in $sheet.records.Values) { $writer.Write($between); $writer.Write($record); $between = ",`n" }
      $writer.Write("`n]")
    }
    $writer.Write("`n}`n")
  } finally { $writer.Dispose() }
}

# Reads the finished file from start to end, which fails if any of it isn't
# valid JSON, and counts the records.
function Test-Json([string]$path, $sheets) {
  $stream = [IO.File]::OpenRead($path)
  $reader = [Runtime.Serialization.Json.JsonReaderWriterFactory]::CreateJsonReader($stream, [Xml.XmlDictionaryReaderQuotas]::Max)
  $counts = @{}
  $list = ''
  try {
    while ($reader.Read()) {
      if ($reader.NodeType -ne 'Element') { continue }
      if ($reader.Depth -eq 1) { $list = $reader.LocalName; $counts[$list] = 0 }
      elseif ($reader.Depth -eq 2) { $counts[$list]++ }
    }
  } finally { $reader.Dispose(); $stream.Dispose() }
  foreach ($sheet in $sheets) {
    if ($counts[$sheet.name] -ne $sheet.records.Count) { throw "The saved JSON file is damaged ($($sheet.title))." }
  }
}

# --- The backup ---------------------------------------------------------------
function Get-Sheet($sheet) {
  $rows = New-Object Collections.Specialized.OrderedDictionary
  $records = New-Object Collections.Specialized.OrderedDictionary
  $store = Join-Path $data "$($sheet.name).csv"
  $recordStore = Join-Path $data "$($sheet.name).jsonl"
  $since = ''
  if ($sheet.keepOld -and (Test-Path -LiteralPath $store)) {
    foreach ($old in Import-Csv -LiteralPath $store -Encoding UTF8) {
      $fields = $old.PSObject.Properties
      # A column added to the app later is blank for older rows.
      $rows[$old.'#id'] = [string[]]@(foreach ($name in $sheet.columns) { if ($fields[$name]) { $fields[$name].Value } else { '' } })
    }
    if (Test-Path -LiteralPath $recordStore) {
      foreach ($line in [IO.File]::ReadLines($recordStore)) {
        # A line cut short by a power cut is left out, and so noticed below.
        if ($line -match '^\{"id":"([^"]+)".*\}$') { $records[$matches[1]] = $line }
      }
    }
    # Ask only for changes, but only if nothing is missing from the copy here;
    # otherwise everything is fetched again.
    if ($state.coveredTo -and $rows.Count -eq $state.counts[$sheet.name] -and $records.Count -eq $state.records[$sheet.name]) {
      # Ten minutes of overlap for changes that were being saved at the time.
      $since = ([DateTimeOffset]::Parse($state.coveredTo, [Globalization.CultureInfo]::InvariantCulture)).UtcDateTime.AddMinutes(-10).ToString("yyyy-MM-ddTHH:mm:ss.fff'Z'")
    } elseif ($state.coveredTo) { Write-Log "NOTE The saved copy of $($sheet.name) was incomplete ($($rows.Count) of $($state.counts[$sheet.name]) rows, $($records.Count) of $($state.records[$sheet.name]) records), so everything was fetched again" }
  }

  $after = ''
  do {
    $page = Invoke-Site "?sheet=$($sheet.name)&since=$([Uri]::EscapeDataString($since))&after=$([Uri]::EscapeDataString($after))" $null
    foreach ($row in @($page.rows)) {
      $rows[$row.id] = [string[]]@($row.cells)
      $records[$row.id] = $row.raw
    }
    $after = $page.next
  } while ($after)

  @{ name = $sheet.name; title = $sheet.title; keepOld = $sheet.keepOld; columns = @($sheet.columns); byId = $rows; rows = @($rows.Values); records = $records; store = $store; recordStore = $recordStore }
}

function Save-Store($sheet) {
  $new = "$($sheet.store).new"
  $writer = New-Object IO.StreamWriter $new, $false, (New-Object Text.UTF8Encoding $true)
  try {
    $quote = { param($cells) '"' + ((@($cells) | ForEach-Object { "$_".Replace('"', '""') }) -join '","') + '"' }
    $writer.WriteLine((& $quote (@('#id') + $sheet.columns)))
    foreach ($id in $sheet.byId.Keys) { $writer.WriteLine((& $quote (@($id) + $sheet.byId[$id]))) }
  } finally { $writer.Dispose() }
  Move-Item -LiteralPath $new -Destination $sheet.store -Force
  [IO.File]::WriteAllLines("$($sheet.recordStore).new", [string[]]@($sheet.records.Values), $utf8)
  Move-Item -LiteralPath "$($sheet.recordStore).new" -Destination $sheet.recordStore -Force
}

# Gives a finished file its name for the day, and returns that name.
function Move-IntoPlace([string]$temp, [string]$ending) {
  $name = "GatePass_$($day.ToString('yyyy-MM-dd'))$ending"
  try { Move-Item -LiteralPath $temp -Destination (Join-Path $folder $name) -Force }
  catch {
    # Today's file is open in Excel.
    $name = "GatePass_$($day.ToString('yyyy-MM-dd'))_$($started.ToString('HHmm'))$ending"
    Move-Item -LiteralPath $temp -Destination (Join-Path $folder $name) -Force
  }
  $name
}

# Saves the photos that aren't here yet. Returns how many are here and which
# ones the app doesn't have.
function Save-Photos($visitors) {
  $column = [array]::IndexOf([string[]]$visitors.columns, 'Photo File')
  $have = 0
  $gone = @()
  foreach ($id in $visitors.byId.Keys) {
    $name = $visitors.byId[$id][$column]
    if (-not $name) { continue }
    if ($name -notmatch '^Photos\\\d{4}-\d{2}\\[\w-]+\.jpg$') { throw "The photo name $name is not allowed." }
    $path = Join-Path $folder $name
    if (-not [IO.File]::Exists($path)) {
      [void][IO.Directory]::CreateDirectory((Split-Path -Parent $path))
      if (-not (Invoke-Site "?photo=$([Uri]::EscapeDataString($id))" $null 5 $path)) { $gone += $name; continue }
    }
    $have++
  }
  @{ have = $have; gone = $gone }
}

# Copies only the photos the second folder doesn't have yet.
function Copy-Photos([string]$to) {
  $from = Join-Path $folder 'Photos'
  if (-not (Test-Path -LiteralPath $from)) { return }
  foreach ($file in [IO.Directory]::EnumerateFiles($from, '*.jpg', 'AllDirectories')) {
    $copy = Join-Path $to $file.Substring($folder.Length + 1)
    if (-not [IO.File]::Exists($copy)) {
      [void][IO.Directory]::CreateDirectory((Split-Path -Parent $copy))
      Copy-Item -LiteralPath $file -Destination "$copy.new" -Force
      Move-Item -LiteralPath "$copy.new" -Destination $copy -Force
    }
  }
}

function Save-State($lastGood, [string]$coveredTo, $counts, $records) {
  [IO.File]::WriteAllText("$stateFile.new", (@{ lastGood = $lastGood; coveredTo = $coveredTo; counts = $counts; records = $records } | ConvertTo-Json), $utf8)
  Move-Item -LiteralPath "$stateFile.new" -Destination $stateFile -Force
}

function Invoke-Backup {
  [void](New-Item -ItemType Directory -Force -Path $data)
  $info = Invoke-Site '' $null
  $sheets = @(foreach ($sheet in $info.sheets) { Get-Sheet $sheet })

  $tempExcel = Join-Path $program 'new.xlsx'
  $tempJson = Join-Path $program 'new.json'
  Save-Workbook $tempExcel $sheets
  Test-Workbook $tempExcel $sheets
  Save-Json $tempJson $sheets $info.now
  Test-Json $tempJson $sheets
  $names = @(
    Move-IntoPlace $tempExcel '.xlsx'
    Move-IntoPlace $tempJson '.json'
  )

  foreach ($sheet in $sheets) { if ($sheet.keepOld) { Save-Store $sheet } }
  $counts = @{}
  $records = @{}
  $lost = 0
  foreach ($sheet in $sheets) {
    if (-not $sheet.keepOld) { continue }
    $counts[$sheet.name] = $sheet.rows.Count
    $records[$sheet.name] = $sheet.records.Count
    $lost += $sheet.rows.Count - $sheet.records.Count
  }
  Save-State $state.lastGood $info.now $counts $records

  # After the files, so that a problem with a photo can't hold those up. If it
  # stops here, the next hourly run goes on with the photos that are left.
  $photos = Save-Photos @($sheets | Where-Object { $_.name -eq 'visitors' })[0]

  $warnings = @()
  # Only if the copy in Program\data was damaged after records were removed from the app.
  if ($lost -gt 0) { $warnings += "$lost old records are in the Excel file but not in the JSON file. Keep the older JSON files." }
  if ($photos.gone) { $warnings += "$($photos.gone.Count) photos are missing from the app, such as $($photos.gone[0])." }
  if ($settings.secondFolder) {
    # Copying to a folder that is gone would quietly make a file with its name.
    try {
      if (-not (Test-Path -LiteralPath $settings.secondFolder -PathType Container)) { throw "not found" }
      foreach ($name in $names) { Copy-Item -LiteralPath (Join-Path $folder $name) -Destination $settings.secondFolder -Force }
      Copy-Photos $settings.secondFolder
    } catch { $warnings += "The second copy could not be saved in $($settings.secondFolder)." }
  }
  $free = (New-Object IO.DriveInfo $folder).AvailableFreeSpace
  if ($free -lt 10GB) { $warnings += "The backup PC has only $([Math]::Floor($free / 1GB)) GB free. Move older backup files to another drive." }
  foreach ($warning in $warnings) { Write-Log "WARNING $warning" }

  $report = @{ action = 'saved'; file = ($names -join ' and '); visitors = $counts['visitors']; photos = $photos.have; computer = $env:COMPUTERNAME }
  if ($warnings) { $report.warning = $warnings -join ' ' }
  [void](Invoke-Site '' $report)

  # Only now is it finished; until here, the next hourly run starts again.
  Save-State $started.ToString('s') $info.now $counts $records
  if (Test-Path -LiteralPath $runNowFile) { Remove-Item -LiteralPath $runNowFile -Force }
  Write-Log "SAVED $($names -join ' and ') with $($counts['visitors']) visits and $($photos.have) photos"
}

try {
  if ((Test-Path -LiteralPath $logFile) -and (Get-Item -LiteralPath $logFile).Length -gt 1MB) {
    Move-Item -LiteralPath $logFile -Destination "$logFile.old" -Force
  }
  Invoke-Backup
} catch {
  $reason = $_.Exception.Message
  try { [void](Invoke-Site '' @{ action = 'failed'; error = $reason.Substring(0, [Math]::Min(400, $reason.Length)) } 1) } catch { }
  Write-Log "FAILED $reason"
  exit 1
}

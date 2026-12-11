# Windows part of the machine setup. Writes what it found to the facts file ($args[0]).
$facts = $args[0]
function Note($s) { Write-Host $s; Add-Content -Path $facts -Value $s -Encoding utf8 }

$os = Get-CimInstance Win32_OperatingSystem
Note "os: $($os.Caption) $($os.Version) $env:PROCESSOR_ARCHITECTURE"
try { Set-DisplayResolution -Width 1280 -Height 800 -Force -ErrorAction Stop | Out-Null; Note "resolution: set 1280x800" }
catch {
  try { Set-DisplayResolution -Width 1280 -Height 720 -Force -ErrorAction Stop | Out-Null; Note "resolution: set 1280x720" }
  catch { Note "resolution: not changed ($($_.Exception.Message))" }
}
$ss = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer' -Name SmartScreenEnabled -ErrorAction SilentlyContinue).SmartScreenEnabled
$ssPol = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\System' -Name EnableSmartScreen -ErrorAction SilentlyContinue).EnableSmartScreen
Note "smartscreen: explorer=$ss policy=$ssPol"
$lua = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -Name EnableLUA -ErrorAction SilentlyContinue).EnableLUA
Note "uac EnableLUA: $lua"
try { $d = Get-MpComputerStatus -ErrorAction Stop; Note "defender realtime: $($d.RealTimeProtectionEnabled)" } catch { Note "defender: not readable" }
$eps = @(Get-PnpDevice -Class AudioEndpoint -Status OK -ErrorAction SilentlyContinue | ForEach-Object { $_.FriendlyName })
Note "audio endpoints: $($eps -join ';')"
Note "audio service: $((Get-Service AudioSrv -ErrorAction SilentlyContinue).Status)"
$b = @()
foreach ($p in @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Mozilla Firefox\firefox.exe")) { if (Test-Path $p) { $b += (Split-Path $p -Leaf) } }
Note "browsers: $($b -join ' ')"
exit 0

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

# The runner user has microphone access set to Deny. A home PC has it on.
foreach ($k in @('HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone', 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged')) {
  New-Item -Path $k -Force | Out-Null; Set-ItemProperty -Path $k -Name Value -Value 'Allow' -Type String
}
Note "microphone privacy: set to Allow (the runner default is Deny)"

# A home user's browser is past its first-run screens.
New-Item -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' -Force | Out-Null
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' -Name HideFirstRunExperience -Value 1 -Type DWord
Note "edge first-run screens: off"

# The runner's own console window is on the desktop. A tester who closes it ends the machine, so hide it.
Add-Type @"
using System; using System.Runtime.InteropServices;
public class BtWin { [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n); }
"@
Get-Process | Where-Object { $_.MainWindowTitle -like '*hosted-compute-agent*' -or $_.MainWindowTitle -like '*GitHub\Host*' -or $_.MainWindowTitle -like '*actions-runner*' } | ForEach-Object {
  [BtWin]::ShowWindow($_.MainWindowHandle, 0) | Out-Null; Note "runner window hidden: $($_.ProcessName)"
}
exit 0

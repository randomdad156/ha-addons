<#
Installs the Atelier print relay for the current Windows user.

  powershell -ExecutionPolicy Bypass -File install.ps1 [-PrinterName Y813BT] [-Port COM3] [-Listen 8732] [-NoFirewall]

- copies atelier_print_relay.py to %USERPROFILE%\AtelierPrintRelay
- finds the COM port of the paired Bluetooth printer (or uses -Port)
- keeps the existing key, or makes a new one
- starts the relay now and at every logon (Startup folder, no window)
- adds a watchdog task that starts it again within 5 minutes if it ever stops
- adds "Send to > Atelier label printer" for PDFs (installs the PDF reader, pypdfium2)
- allows it through Windows Firewall for the local network (asks for admin once)
Prints the address and key to enter in Atelier.
#>
param(
    [string]$PrinterName = "Y813BT",
    [string]$Port = "",
    [int]$Listen = 8732,
    [switch]$NoFirewall
)
$ErrorActionPreference = "Stop"
$dir = Join-Path $env:USERPROFILE "AtelierPrintRelay"   # not AppData: Store Python cannot see it
New-Item -ItemType Directory -Force $dir | Out-Null
Copy-Item (Join-Path $PSScriptRoot "atelier_print_relay.py") $dir -Force
Copy-Item (Join-Path $PSScriptRoot "atelier_print_file.py") $dir -Force
Copy-Item (Join-Path $PSScriptRoot "atelier_relay_watchdog.py") $dir -Force
$script = Join-Path $dir "atelier_print_relay.py"

# --- the printer's Bluetooth serial port
if (-not $Port) {
    $bt = Get-PnpDevice -Class Bluetooth -PresentOnly | Where-Object { $_.FriendlyName -like "$PrinterName*" } | Select-Object -First 1
    if (-not $bt) { throw "No paired Bluetooth device named $PrinterName*. Pair the printer first, or pass -Port COMx." }
    $mac = ($bt.InstanceId -split "_")[-1]
    $com = Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPDeviceID -like "BTHENUM*" -and $_.PNPDeviceID -like "*$mac*" -and $_.Name -match "\((COM\d+)\)" } | Select-Object -First 1
    if (-not $com) { throw "$($bt.FriendlyName) is paired but has no serial (COM) port. Pass -Port COMx." }
    $Port = [regex]::Match($com.Name, "COM\d+").Value
    Write-Host "Printer $($bt.FriendlyName) is on $Port"
}

# --- settings (the key survives reinstalls)
$cfgPath = Join-Path $dir "config.json"
$key = $null
if (Test-Path $cfgPath) { $key = (Get-Content $cfgPath -Raw | ConvertFrom-Json).key }
if (-not $key) { $key = -join ((1..32) | ForEach-Object { "{0:x}" -f (Get-Random -Maximum 16) }) }
[IO.File]::WriteAllText($cfgPath, (@{ key = $key; port = $Port; listen = $Listen } | ConvertTo-Json))

# --- python
$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pyw) { throw "Python 3 is needed (pythonw.exe not found)." }

# --- start at logon, without a window
$lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Atelier print relay.lnk"
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = '"' + $script + '"'
$s.WorkingDirectory = $dir
$s.Save()

# --- watchdog: every 5 minutes, start the relay again if it is not running (this user, no window)
$action = New-ScheduledTaskAction -Execute $pyw -Argument ('"' + (Join-Path $dir "atelier_relay_watchdog.py") + '"') -WorkingDirectory $dir
$every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "Atelier print relay watchdog" -Action $action -Trigger $every -Settings $settings `
    -Principal $principal -Description "Starts the Atelier print relay again if it stops" -Force | Out-Null

# --- Send to > Atelier label printer (print PDFs from this computer)
$py = Join-Path (Split-Path $pyw) "python.exe"
& $py -m pip install --user --quiet --disable-pip-version-check --no-warn-script-location pypdfium2
if ($LASTEXITCODE -ne 0) { Write-Warning "Could not install the PDF reader (pypdfium2); Send to will not work until it is." }
$s = $sh.CreateShortcut((Join-Path ([Environment]::GetFolderPath("SendTo")) "Atelier label printer.lnk"))
$s.TargetPath = $pyw
$s.Arguments = '"' + (Join-Path $dir "atelier_print_file.py") + '"'
$s.WorkingDirectory = $dir
$s.Description = "Print PDFs on the Atelier label printer (one 4x6 label per page)"
$s.Save()

# --- restart it now
Get-CimInstance Win32_Process | Where-Object { $_.Name -like "python*" -and $_.CommandLine -like "*atelier_print_relay.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Seconds 1
Start-Process -FilePath $pyw -ArgumentList ('"' + $script + '"') -WorkingDirectory $dir -WindowStyle Hidden

# --- firewall: local network only
$rule = "Atelier print relay"
if (-not $NoFirewall -and -not (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue)) {
    $cmd = "New-NetFirewallRule -DisplayName '$rule' -Direction Inbound -Protocol TCP -LocalPort $Listen -RemoteAddress LocalSubnet -Action Allow -Profile Any | Out-Null"
    try {
        Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "-NoProfile", "-Command", $cmd
    } catch {
        Write-Warning "Firewall rule not added (admin refused). Atelier cannot reach the relay until it is."
    }
}

$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.PrefixOrigin -in "Dhcp", "Manual" -and $_.InterfaceAlias -notmatch "Loopback|NordLynx|vEthernet" } | Select-Object -First 1).IPAddress
Write-Host ""
Write-Host "Atelier print relay is running."
Write-Host "  In Atelier's add-on Configuration set:"
Write-Host "    printer_device: http://$($ip):$Listen"
Write-Host "    printer_key:    $key"

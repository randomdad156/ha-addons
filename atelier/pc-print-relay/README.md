# Atelier print relay (Windows)

Lets Atelier print shipping labels on a label printer that is paired with a Windows
computer over Bluetooth, for when the printer is not plugged into Home Assistant.

Atelier sends each label to the relay on your computer over your home network; the
relay passes it to the printer's Bluetooth serial (COM) port.

## Install

1. Pair the printer with the computer in Windows Bluetooth settings.
2. Run, in this folder:

   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```

   It finds the printer's COM port, starts the relay (and at every logon, without a
   window), adds a watchdog task that starts the relay again within 5 minutes if it
   ever stops (Task Scheduler: "Atelier print relay watchdog"), allows it through Windows Firewall for the local network only (one admin
   prompt) and prints the two values for Atelier.
3. In Home Assistant: Settings > Add-ons > Atelier > Configuration, set
   `printer_device` to the address it printed (e.g. `http://192.168.1.20:8732`) and
   `printer_key` to the key, then restart the add-on.

Needs Python 3 (the relay uses the standard library only; the installer adds the PDF
reader `pypdfium2` for printing PDFs from the computer). Give the computer a fixed address in your
router (DHCP reservation) so Atelier always finds it.

The computer has to be on and awake, and within Bluetooth range of the printer,
when a label prints; otherwise Atelier says the printer is not reachable and the
label can be reprinted later. The relay only accepts requests carrying the key.

Every minute (and after each label) the relay checks the printer by opening its COM port,
which connects to it over Bluetooth without printing anything, and reports the result to
Atelier for its Printer light. After updating the relay, run `install.ps1` again (or restart
the relay) so the new version runs.

## Printing PDFs from the computer

Windows does not list the label printer in print dialogs (it is only a Bluetooth serial
port, without a Windows printer driver). To print a PDF on it, right-click the file and
choose **Send to > Atelier label printer** (on Windows 11: **Show more options** first).
Several files can be selected at once. Each page becomes one 4x6 label: a landscape page
is turned to fit, everything is scaled to the label and printed in pure black and white.
It goes through the relay, so it never collides with a label from Atelier; a problem
(printer off or out of range, not a PDF) is shown in a message box.

Settings and log: `%USERPROFILE%\AtelierPrintRelay` (`config.json`, `relay.log`).
To remove: delete "Atelier print relay" from the Startup folder
(`shell:startup`), the task "Atelier print relay watchdog" in Task Scheduler,
"Atelier label printer" from `shell:sendto`, the firewall rule of the same name and that folder.

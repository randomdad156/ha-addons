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
   window), allows it through Windows Firewall for the local network only (one admin
   prompt) and prints the two values for Atelier.
3. In Home Assistant: Settings > Add-ons > Atelier > Configuration, set
   `printer_device` to the address it printed (e.g. `http://192.168.1.20:8732`) and
   `printer_key` to the key, then restart the add-on.

Needs Python 3 (standard library only). Give the computer a fixed address in your
router (DHCP reservation) so Atelier always finds it.

The computer has to be on and awake, and within Bluetooth range of the printer,
when a label prints; otherwise Atelier says the printer is not reachable and the
label can be reprinted later. The relay only accepts requests carrying the key.

Settings and log: `%USERPROFILE%\AtelierPrintRelay` (`config.json`, `relay.log`).
To remove: delete "Atelier print relay" from the Startup folder
(`shell:startup`), the firewall rule of the same name and that folder.

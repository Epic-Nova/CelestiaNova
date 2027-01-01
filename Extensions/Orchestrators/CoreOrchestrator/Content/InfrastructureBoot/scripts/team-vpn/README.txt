Celestia VPN · one account, one device

This ZIP contains your private WireGuard profile. Do not share it. Before running any
script compare the SHA-256 of the ZIP with the one from your network operator on
a separate trusted channel. Substitute the downloaded file name below.

  Windows PowerShell    Get-FileHash -Algorithm SHA256 .\CelestiaVPN.zip
  macOS                 shasum -a 256 CelestiaVPN.zip
  Linux                 sha256sum CelestiaVPN.zip

Only if it matches, extract all files into a private folder.

Install Python 3.9 or later and WireGuard first. Keep other tunnels to the same
network disconnected. The installer asks for the SHA-256 fingerprint of the
INTERNAL ROOT CERTIFICATE. Obtain it from the operator, independently of this ZIP.
It verifies the dashboard over the tunnel before adding system trust.
A trusted root can authenticate other sites too. Install only on authorized devices.

Windows
  Install official WireGuard for Windows and the Python launcher (py).
  Run Windows.cmd as administrator. To disconnect, from an elevated terminal
  in this directory run .\Windows.cmd disconnect

macOS
  In Terminal run brew install python wireguard-tools wireguard-go
  In the extracted directory run sh macOS.command
  Disconnect with sh macOS.command disconnect

Linux
  On Ubuntu use sudo apt install python3 wireguard-tools ca-certificates
  In the extracted directory run sh Linux.sh
  Disconnect with sh Linux.sh disconnect

Only 10.77.240.1/32 goes through this tunnel. The installer adds one managed
dashboard.network.epicnova.net line to the hosts file. Use the script to disconnect
so the public DNS answer is visible again. Re-run connect after restart if needed.
The profile and CA stay installed. Windows uses a WireGuard tunnel service.

Dashboard    https://dashboard.network.epicnova.net/network/control/
For a lost device ask the network operator to revoke the peer immediately.
Disconnecting or deleting the ZIP does not revoke the peer.
Remove the CA only after checking no other service needs it. Match its fingerprint
in Keychain Access (System) or Manage computer certificates (Trusted Root).
On Linux remove only the matching celestia-team.crt from the system CA anchors
and refresh them with update-ca-certificates or update-ca-trust extract.

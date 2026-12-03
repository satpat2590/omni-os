<#
.SYNOPSIS
  Join this Windows PC to the Omni OS home lab: an OpenSSH server that accepts the lab's keys.

.DESCRIPTION
  Run once in an elevated PowerShell (Run as administrator), from the account the lab should log
  in as:

    powershell -ExecutionPolicy Bypass -File setup-windows.ps1 -AuthorizedKey "ssh-ed25519 AAAA... omni-lab-controller"

  It installs and starts the OpenSSH Server, opens port 22 on private networks only, makes
  PowerShell the SSH shell, gives this account its own key (so it can reach the other machines),
  and trusts the keys you pass. It prints what the controller needs: the host name, address,
  hardware address (for a DHCP reservation) and this machine's public key.

  Run it again with -DisablePasswords once key login works, so SSH stops accepting passwords.
  Safe to run more than once.
#>
#Requires -RunAsAdministrator
param(
    [string[]]$AuthorizedKey = @(),
    [switch]$DisablePasswords
)
$ErrorActionPreference = 'Stop'
$sshDir = Join-Path $env:ProgramData 'ssh'
$utf8 = New-Object System.Text.UTF8Encoding($false)   # sshd rejects files with a byte-order mark

function Say($text) { Write-Host "omni-lab: $text" }

# 1. The OpenSSH Server, running now and at boot.
$server = Get-WindowsCapability -Online | Where-Object Name -like 'OpenSSH.Server*' | Select-Object -First 1
if ($server.State -ne 'Installed') {
    Say 'installing OpenSSH Server (a few minutes)'
    Add-WindowsCapability -Online -Name $server.Name | Out-Null
}
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd

# 2. Port 22 on private (home) networks only, never public Wi-Fi.
$rule = Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue
if ($rule) {
    Set-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -Enabled True -Profile Private
} else {
    New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True `
        -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Profile Private | Out-Null
}
$public = Get-NetConnectionProfile | Where-Object NetworkCategory -eq 'Public'
foreach ($p in $public) {
    Say "WARNING: '$($p.Name)' is a Public network, so SSH is blocked on it. If this is your home network, run:"
    Say "  Set-NetConnectionProfile -InterfaceIndex $($p.InterfaceIndex) -NetworkCategory Private"
}

# 3. PowerShell as the shell for SSH sessions (the lab's commands are written for it).
New-Item -Path 'HKLM:\SOFTWARE\OpenSSH' -Force | Out-Null
New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -PropertyType String -Force `
    -Value (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') | Out-Null

# 4. This account's own key, for reaching the other lab machines.
$userSsh = Join-Path $env:USERPROFILE '.ssh'
$ownKey = Join-Path $userSsh 'id_ed25519'
New-Item -ItemType Directory -Force -Path $userSsh | Out-Null
if (-not (Test-Path $ownKey)) {
    # A raw argument string, so the empty passphrase survives every PowerShell version's quoting.
    $comment = "$env:USERNAME@$env:COMPUTERNAME"
    Start-Process -FilePath ssh-keygen -NoNewWindow -Wait `
        -ArgumentList "-q -t ed25519 -N `"`" -C `"$comment`" -f `"$ownKey`""
}

# 5. Trust the lab's keys. Administrators' keys live in one machine-wide file that only
#    Administrators and SYSTEM may read; sshd ignores it otherwise.
$authFile = Join-Path $sshDir 'administrators_authorized_keys'
$existing = @()
if (Test-Path $authFile) { $existing = @(Get-Content $authFile | Where-Object { $_.Trim() }) }
$added = 0
foreach ($key in $AuthorizedKey) {
    $key = $key.Trim()
    if (-not ($key -match '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-\S+) \S+')) { throw "Not an SSH public key: $key" }
    $body = ($key -split ' ')[1]
    if (-not ($existing | Where-Object { ($_ -split ' ')[1] -eq $body })) { $existing += $key; $added++ }
}
[System.IO.File]::WriteAllLines($authFile, [string[]]$existing, $utf8)
icacls $authFile /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F' | Out-Null
Say "trusted keys: $($existing.Count) ($added new)"

# 6. Optionally, keys only.
$config = Join-Path $sshDir 'sshd_config'
if ($DisablePasswords) {
    $text = Get-Content $config -Raw
    $text = [regex]::Replace($text, '(?m)^\s*#?\s*PasswordAuthentication\s+\S+.*$', 'PasswordAuthentication no')
    if ($text -notmatch '(?m)^PasswordAuthentication no') { $text = "PasswordAuthentication no`r`n" + $text }
    [System.IO.File]::WriteAllText($config, $text, $utf8)
    Say 'passwords are now refused over SSH'
}
Restart-Service sshd

# 7. What the controller needs.
$route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1
$adapter = Get-NetAdapter -InterfaceIndex $route.InterfaceIndex
$address = (Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 | Select-Object -First 1).IPAddress
Write-Host ''
Write-Host '--- omni-lab host ---'
Write-Host "os: windows"
Write-Host "hostname: $env:COMPUTERNAME"
Write-Host "user: $env:USERNAME"
Write-Host "address: $address"
Write-Host "hardware-address: $($adapter.MacAddress) ($($adapter.Name))"
Write-Host "public-key: $(Get-Content "$ownKey.pub")"
Write-Host '--- end ---'

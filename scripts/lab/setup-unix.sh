#!/bin/sh
# Join this Linux or macOS machine to the Omni OS home lab: an SSH server that accepts the lab's keys.
#
#   sh setup-unix.sh [--disable-passwords] "ssh-ed25519 AAAA... omni-lab-controller" [more keys...]
#
# Run as the account the lab should log in as (not root); it uses sudo where it must. It installs
# and starts the SSH server (openssh-server on Linux, Remote Login on macOS), gives this account its
# own key (so it can reach the other machines), and trusts the keys you pass. It prints what the
# controller needs: host name, address, hardware address (for a DHCP reservation) and public key.
# Run it again with --disable-passwords once key login works. Safe to run more than once.
set -eu

say() { printf 'omni-lab: %s\n' "$*"; }
disable_passwords=0
if [ "${1:-}" = "--disable-passwords" ]; then disable_passwords=1; shift; fi
[ "$(id -u)" -ne 0 ] || { say "run this as the lab account, not root"; exit 1; }
os=$(uname -s)

# 1. The SSH server, running now and at boot.
case "$os" in
Linux)
    if ! command -v sshd >/dev/null 2>&1 && [ ! -x /usr/sbin/sshd ]; then
        if command -v apt-get >/dev/null 2>&1; then
            sudo apt-get update -qq && sudo apt-get install -y -qq openssh-server avahi-daemon
        elif command -v dnf >/dev/null 2>&1; then
            sudo dnf install -y -q openssh-server avahi
        else
            say "install openssh-server with your package manager, then rerun"; exit 1
        fi
    fi
    unit=ssh
    systemctl list-unit-files ssh.service >/dev/null 2>&1 || unit=sshd
    sudo systemctl enable --now "$unit" >/dev/null 2>&1 || sudo systemctl enable --now sshd
    # Firewalls: open SSH only when one is active, and only for SSH.
    if command -v ufw >/dev/null 2>&1 && sudo ufw status 2>/dev/null | grep -q "Status: active"; then
        sudo ufw allow OpenSSH >/dev/null
    elif command -v firewall-cmd >/dev/null 2>&1 && sudo firewall-cmd --state >/dev/null 2>&1; then
        sudo firewall-cmd --quiet --permanent --add-service=ssh && sudo firewall-cmd --quiet --reload
    fi
    ;;
Darwin)
    if ! nc -z -G 2 127.0.0.1 22 >/dev/null 2>&1; then   # Remote Login is off
        sudo systemsetup -setremotelogin on >/dev/null 2>&1 || {
            say "turn on System Settings > General > Sharing > Remote Login, then rerun"; exit 1; }
    fi
    ;;
*) say "unsupported system: $os"; exit 1 ;;
esac

# 2. This account's own key, for reaching the other lab machines.
umask 077
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
[ -f "$HOME/.ssh/id_ed25519" ] || ssh-keygen -q -t ed25519 -N "" -C "$(id -un)@$(hostname -s)" -f "$HOME/.ssh/id_ed25519"

# 3. Trust the lab's keys (each once, matched on the key itself, not its comment).
auth="$HOME/.ssh/authorized_keys"
touch "$auth"
chmod 600 "$auth"
added=0
for key in "$@"; do
    case "$key" in
    ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*\ *) ;;
    *) say "not an SSH public key: $key"; exit 1 ;;
    esac
    body=$(printf '%s\n' "$key" | awk '{print $2}')
    if ! awk -v b="$body" '$2 == b {found=1} END {exit !found}' "$auth"; then
        printf '%s\n' "$key" >> "$auth"
        added=$((added + 1))
    fi
done
say "trusted keys: $(grep -c . "$auth" || true) ($added new)"

# 4. Optionally, keys only.
if [ "$disable_passwords" = 1 ]; then
    if [ -d /etc/ssh/sshd_config.d ] && grep -qi "^Include /etc/ssh/sshd_config.d" /etc/ssh/sshd_config; then
        printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' |
            sudo tee /etc/ssh/sshd_config.d/10-omni-lab.conf >/dev/null
        if [ "$os" = Linux ]; then sudo systemctl reload "$unit" 2>/dev/null || sudo systemctl reload sshd; fi
        say "passwords are now refused over SSH"
    else
        say "this sshd has no sshd_config.d; set PasswordAuthentication no in /etc/ssh/sshd_config yourself"
    fi
fi

# 5. What the controller needs.
if [ "$os" = Darwin ]; then
    iface=$(route -n get default 2>/dev/null | awk '/interface:/ {print $2}')
    address=$(ipconfig getifaddr "$iface" 2>/dev/null || true)
    hw=$(ifconfig "$iface" 2>/dev/null | awk '/ether/ {print $2}')
else
    iface=$(ip route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") print $(i + 1); exit}')
    address=$(ip -4 -o addr show dev "$iface" 2>/dev/null | awk '{split($4, a, "/"); print a[1]; exit}')
    hw=$(cat "/sys/class/net/$iface/address" 2>/dev/null || true)
fi
echo
echo "--- omni-lab host ---"
echo "os: $(printf '%s' "$os" | tr '[:upper:]' '[:lower:]')"
echo "hostname: $(hostname -s)"
echo "user: $(id -un)"
echo "address: $address"
echo "hardware-address: $hw ($iface)"
echo "public-key: $(cat "$HOME/.ssh/id_ed25519.pub")"
echo "--- end ---"

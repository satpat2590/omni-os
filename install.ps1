# Windows host install. Usage:
#   .\install.ps1
#   .\install.ps1 check | test | uninstall | update
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if (-not $python) {
  Write-Error "Install Python 3 and rerun .\install.ps1"
}
& $python.Source "$root\scripts\local.py" @args
exit $LASTEXITCODE

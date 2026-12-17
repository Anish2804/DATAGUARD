<#
Start DATAGUARD automatically when you sign in to Windows (no administrator rights needed).

  powershell -ExecutionPolicy Bypass -File scripts\windows\autostart.ps1 -Distro Ubuntu
  powershell -ExecutionPolicy Bypass -File scripts\windows\autostart.ps1 -Remove
#>
param([string]$Distro = "Ubuntu", [switch]$Remove)
$ErrorActionPreference = "Stop"
$shortcut = Join-Path ([Environment]::GetFolderPath("Startup")) "DATAGUARD.lnk"

if ($Remove) {
    if (Test-Path $shortcut) { Remove-Item $shortcut }
    "Autostart removed. WSL keeps running until you sign out or run 'wsl --shutdown'."
    return
}
if ($Distro -notmatch '^[\w.-]+$') { throw "Invalid distribution name: $Distro" }
wsl.exe -d $Distro --exec systemctl is-enabled --quiet docker
if ($LASTEXITCODE -ne 0) { throw "Docker is not enabled in '$Distro'. Run there: sudo systemctl enable docker" }

$link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut)
$link.TargetPath = Join-Path $env:WINDIR "System32\wscript.exe"
$link.Arguments = '"{0}" {1}' -f (Join-Path $PSScriptRoot "keep-wsl-running.vbs"), $Distro
$link.Description = "Keeps WSL ($Distro) running so the DATAGUARD containers start at sign-in"
$link.Save()
Start-Process $shortcut
"Autostart installed: $shortcut"

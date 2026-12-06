# Makes JobBot start automatically (hidden, no window) every time you log in to Windows.
# Run once:   powershell -ExecutionPolicy Bypass -File install_autostart.ps1
# Undo:       powershell -ExecutionPolicy Bypass -File install_autostart.ps1 -Remove
param([switch]$Remove)
$startup = [Environment]::GetFolderPath("Startup")
$lnk = Join-Path $startup "JobBot Server.lnk"
if ($Remove) {
    Remove-Item $lnk -ErrorAction SilentlyContinue
    Write-Host "Autostart removed."
    exit
}
$pythonw = (Get-Command pythonw -ErrorAction Stop).Source
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = $pythonw
$s.Arguments = '"' + (Join-Path $PSScriptRoot "server.py") + '"'
$s.WorkingDirectory = $PSScriptRoot
$s.Description = "JobBot server (phone app backend)"
$s.Save()
Write-Host "Autostart installed: $lnk"
Write-Host "JobBot will start hidden at every login. Logs: data\server.log"

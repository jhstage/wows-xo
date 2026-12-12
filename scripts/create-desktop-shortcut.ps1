# Creates a "Battle Feed" shortcut on your desktop that runs Battle Feed.cmd.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File scripts\create-desktop-shortcut.ps1

$repo = Split-Path -Parent $PSScriptRoot
$target = Join-Path $repo 'Battle Feed.cmd'
if (-not (Test-Path $target)) { throw "Not found: $target" }

$desktop = [Environment]::GetFolderPath('Desktop')   # follows OneDrive desktop redirection
$link = Join-Path $desktop 'Battle Feed.lnk'

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $target
$shortcut.WorkingDirectory = $repo
$shortcut.WindowStyle = 7   # start minimized; the feed opens in its own window
$shortcut.IconLocation = "$env:SystemRoot\System32\imageres.dll,1"
$shortcut.Description = 'World of Warships battle feed (second-monitor window)'
$shortcut.Save()

Write-Output "Shortcut created: $link"

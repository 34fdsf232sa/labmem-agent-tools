$ErrorActionPreference = 'Stop'
$agxMonitor = Join-Path $PSScriptRoot 'windows_autostart.py'
Get-CimInstance Win32_Process -Filter "name='pythonw.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($agxMonitor) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId }
& (Join-Path $env:USERPROFILE '.local\bin\agx.cmd') gateway stop

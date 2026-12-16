$ErrorActionPreference = 'Stop'
$agxMonitor = Join-Path $PSScriptRoot 'windows_autostart.py'
$agxProcesses = Get-CimInstance Win32_Process -Filter "name='pythonw.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($agxMonitor) }
if (-not $agxProcesses) {
    # WMI launches outside a caller's terminal/automation Job Object, so cancelling
    # that caller does not kill the persistent monitor or the gateway it starts.
    $agxPythonw = Join-Path $env:USERPROFILE 'AppData\Local\Programs\Python\Python311\pythonw.exe'
    $agxCommand = '"' + $agxPythonw + '" -X utf8 "' + $agxMonitor + '"'
    $agxCreated = Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
        -Arguments @{CommandLine=$agxCommand;CurrentDirectory=(Split-Path $PSScriptRoot -Parent)}
    if ($agxCreated.ReturnValue -ne 0) {
        throw ('Could not start AGX monitor; WMI returned ' + $agxCreated.ReturnValue)
    }
    Write-Output ('AGX background monitor started: ' + $agxCreated.ProcessId)
}

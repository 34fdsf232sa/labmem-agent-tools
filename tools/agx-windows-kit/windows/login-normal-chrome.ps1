$ErrorActionPreference = 'Stop'
$agxProfile = Join-Path $env:USERPROFILE '.config\agx\cdp-profile'
$agxChrome = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
Write-Host 'Sign in to Google/Gemini in the new Chrome window, then close that entire window.'
$agxBrowserProcess = Start-Process -FilePath $agxChrome -ArgumentList @(
    ('--user-data-dir="' + $agxProfile + '"'),
    '--no-first-run',
    '--no-default-browser-check',
    'https://gemini.google.com/app'
) -PassThru
$agxBrowserProcess.WaitForExit()
& (Join-Path $env:USERPROFILE '.local\bin\agx.cmd') login --cdp --browser chrome
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& (Join-Path $env:USERPROFILE '.local\bin\agx.cmd') status

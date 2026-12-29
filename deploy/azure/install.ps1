<#
.SYNOPSIS
Installs the newest release that was sent to this demo server, or goes back to the one before.

.DESCRIPTION
Run it on the server, as the user who will use NOVA:

  C:\nova-demo\install.ps1          install Python if it is missing, then the newest release
  C:\nova-demo\install.ps1 -Back    return to the release before

NOVA itself backs up its data and tries a release on a copy of it before each switch.
#>
param([switch]$Back, [string]$From = 'C:\nova-demo', [string]$Python)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$PythonVersion = '3.13.17'
$Releases = Join-Path $env:USERPROFILE '.nova\releases'

function Get-Python {
    $there = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
    if (-not (Test-Path $there)) {
        [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
        $file = Join-Path $env:TEMP "python-$PythonVersion-amd64.exe"
        Write-Host "Getting Python $PythonVersion from python.org ..."
        Invoke-WebRequest -UseBasicParsing -OutFile $file `
            -Uri "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe"
        $signed = Get-AuthenticodeSignature $file
        if ($signed.Status -ne 'Valid' -or
            $signed.SignerCertificate.Subject -notmatch '(^|, )O=Python Software Foundation(,|$)') {
            Remove-Item $file
            throw 'That file was not signed by the Python Software Foundation, so it was not run.'
        }
        Start-Process -Wait $file '/quiet InstallAllUsers=0 Include_launcher=0 Include_test=0'
        Remove-Item $file
        if (-not (Test-Path $there)) { throw 'Python was not installed.' }
    }
    $there
}

function Invoke-Nova {
    & $Python -m nova_intelligence.releases @args
    if ($LASTEXITCODE -ne 0) { throw 'NOVA stopped there. The release it used before is still in use.' }
}

function Get-Installed($copy) {
    $file = Join-Path $env:USERPROFILE ".nova\$copy\installed.json"
    if (Test-Path $file) { @(Get-Content -Raw $file | ConvertFrom-Json | ForEach-Object { $_ })[-1].version }
}

$sent = @(Get-ChildItem $From -Filter 'nova-*.zip' |
    Where-Object { $_.Name -match '^nova-\d{1,6}\.\d{1,6}\.\d{1,6}\.zip$' } |
    Sort-Object { [version]$_.BaseName.Substring(5) })
if (-not $sent) { throw "There is no release in $From." }
$version = $sent[-1].BaseName.Substring(5)
if (-not $Python) { $Python = Get-Python }

$place = Join-Path $Releases $version
if (-not (Test-Path $place)) {
    New-Item -ItemType Directory -Force $Releases | Out-Null
    $staged = Join-Path $Releases ('.new-' + [Guid]::NewGuid().ToString('N'))
    try {
        Expand-Archive $sent[-1].FullName $staged
        Move-Item $staged $place
    } finally {
        if (Test-Path $staged) { Remove-Item -Recurse $staged }
    }
}
Push-Location $place
try {
    if ($Back) {
        Invoke-Nova back --env production
    } else {
        # Skips what an earlier run finished before it was stopped.
        foreach ($copy in 'testing', 'production') {
            if ((Get-Installed $copy) -ne $version) { Invoke-Nova use $version --env $copy }
        }
    }
    Invoke-Nova list
} finally {
    Pop-Location
}
Write-Host "`nTo start NOVA:`n  cd $place`n  & '$Python' -m nova_intelligence --dashboard --env production"

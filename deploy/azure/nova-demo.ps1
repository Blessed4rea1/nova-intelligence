<#
.SYNOPSIS
A temporary demo of NOVA on one Windows server in Azure. For made-up data only.

.DESCRIPTION
Run it in Azure Cloud Shell (PowerShell). Read README.md in this folder first.

  ./nova-demo.ps1 deploy -File ./nova-0.1.0.zip    make the server and send NOVA to it
  ./nova-demo.ps1 send -File ./nova-0.2.0.zip      send a newer release to it
  ./nova-demo.ps1 status                           what exists, and so what costs money
  ./nova-demo.ps1 stop                             stop paying for the server, not its disk
  ./nova-demo.ps1 start                            start it again
  ./nova-demo.ps1 delete                           delete everything. Only this ends all costs

Everything is in one resource group, nova-demo, and it touches nothing outside that. The
server takes no connections from the internet.
#>
param(
    [Parameter(Mandatory)][ValidateSet('deploy', 'send', 'status', 'stop', 'start', 'delete')]
    [string]$Action,
    [string]$File,
    [ValidatePattern('^[a-z0-9]+$')][string]$Location = 'denmarkeast',
    [ValidatePattern('^Standard_[A-Za-z0-9_]+$')][string]$Size = 'Standard_B2as_v2',
    [ValidatePattern('^([01][0-9]|2[0-3])[0-5][0-9]$')][string]$ShutdownAt = '2200'
)
$ErrorActionPreference = 'Stop'
$Name = 'nova-demo'
$Mark = 'made-by-nova-demo'
$Image = 'MicrosoftWindowsServer:WindowsServer:2022-datacenter-azure-edition:latest'

# What the server itself does with what is sent. Azure runs it there.
$Receive = @'
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'
$folder = 'C:\nova-demo'
$to = Join-Path $folder '@NAME@'
New-Item -ItemType Directory -Force $folder | Out-Null
Invoke-WebRequest -UseBasicParsing -Uri '@FROM@' -OutFile "$to.partial"
if ((Get-FileHash -Algorithm SHA256 "$to.partial").Hash -ne '@SHA@') {
    Remove-Item "$to.partial"
    throw 'the file that arrived is not the one that was sent'
}
Move-Item -Force "$to.partial" $to
[IO.File]::WriteAllBytes((Join-Path $folder 'install.ps1'), [Convert]::FromBase64String('@INSTALL@'))
Write-Output 'NOVA-RECEIVED @SHA@'
'@

function Invoke-Azure {
    $found = az @args
    if ($LASTEXITCODE -ne 0) { throw "Azure refused: az $($args[0]) $($args[1]) $($args[2])" }
    $found
}

function Test-Group { (Invoke-Azure group exists --name $Name) -eq 'true' }

function Confirm-Group {
    if (-not (Test-Group)) { throw 'There is no demo. Nothing of it exists or costs money.' }
    $tag = Invoke-Azure group show --name $Name --query 'tags.purpose' --output tsv
    if ($tag -ne $Mark) { throw "The group $Name was not made by this script, so it was left alone." }
}

function Get-Release {
    if (-not $File -or -not (Test-Path -PathType Leaf $File)) { throw 'Name a release with -File.' }
    $item = Get-Item $File
    if ($item.Name -notmatch '^nova-\d{1,6}\.\d{1,6}\.\d{1,6}\.zip$') {
        throw "$($item.Name) is not named like a release, such as nova-0.1.0.zip."
    }
    $item
}

function Confirm-Size {
    # Azure offers each subscription its own sizes. A limit on single zones doesn't matter here.
    $found = Invoke-Azure vm list-skus --location $Location --size $Size --all `
        --query "length([?name=='$Size' && !(restrictions[?type=='Location'])])" --output tsv
    if ("$found" -notmatch '^[1-9]') {
        throw "Azure doesn't offer $Size in $Location to this subscription. Nothing was made. Try -Size or -Location."
    }
}

function Show-Price {
    $filter = "armRegionName eq '$Location' and armSkuName eq '$Size' and priceType eq 'Consumption'"
    try {
        $found = Invoke-RestMethod ("https://prices.azure.com/api/retail/prices?currencyCode='GBP'&`$filter=" +
            [Uri]::EscapeDataString($filter))
        $hour = @($found.Items | Where-Object {
            $_.productName -match 'Virtual Machines .*Windows$' -and $_.skuName -notmatch 'Spot|Low Priority'
        })[0].retailPrice
    } catch { $hour = $null }
    if ($hour) {
        Write-Host ("The server costs about GBP {0:N4} an hour while it runs, so GBP {1:N2} for a day." -f
            $hour, ($hour * 24))
    } else {
        Write-Host 'Its price could not be looked up. See https://azure.microsoft.com/pricing/calculator'
    }
    Write-Host ('Its disk (128 GB, about GBP 8 a month) and address (about GBP 3 a month) cost money too, ' +
        'even while it is stopped. Those two were checked in December 2026.')
}

function Send-Release($release) {
    $id = Invoke-Azure account show --query id --output tsv
    $store = 'novademo' + ($id -replace '[^0-9a-f]', '').Substring(0, 16)
    $sha = (Get-FileHash -Algorithm SHA256 $release.FullName).Hash
    $install = [Convert]::ToBase64String([IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'install.ps1')))
    Write-Host "Sending $($release.Name) ..."
    Invoke-Azure storage account create --name $store --resource-group $Name --location $Location `
        --sku Standard_LRS --allow-blob-public-access false --min-tls-version TLS1_2 --https-only true `
        --output none
    $there = '--account-name', $store, '--auth-mode', 'key'
    Invoke-Azure storage container create --name files --public-access off --output none @there
    Invoke-Azure storage blob upload --container-name files --name $release.Name --file $release.FullName `
        --overwrite true --output none @there
    $script = Join-Path ([IO.Path]::GetTempPath()) ('nova-demo-' + [Guid]::NewGuid().ToString('N') + '.ps1')
    try {
        $until = [DateTime]::UtcNow.AddMinutes(60).ToString("yyyy-MM-dd'T'HH:mm'Z'",
            [Globalization.CultureInfo]::InvariantCulture)
        $pass = Invoke-Azure storage blob generate-sas --container-name files --name $release.Name `
            --permissions r --expiry $until --https-only --output tsv @there
        $from = "https://$store.blob.core.windows.net/files/$($release.Name)?$pass"
        if ($from -match "['\s]") { throw 'Azure gave an address that cannot be used.' }
        $text = $Receive.Replace('@NAME@', $release.Name).Replace('@FROM@', $from).Replace('@SHA@',
            $sha).Replace('@INSTALL@', $install)
        [IO.File]::WriteAllText($script, $text)
        $said = Invoke-Azure vm run-command invoke --resource-group $Name --name $Name `
            --command-id RunPowerShellScript --scripts "@$script" --query 'value[].message' --output tsv
    } finally {
        if (Test-Path $script) { Remove-Item $script }
        Invoke-Azure storage blob delete --container-name files --name $release.Name --output none @there
    }
    # Azure calls it a success even if the script failed there.
    if (($said -join "`n") -notmatch "NOVA-RECEIVED $sha") {
        throw "The server did not take the release. It said: $said"
    }
    Write-Host "The server has $($release.Name), exactly as it was sent."
}

function Invoke-Deploy {
    $release = Get-Release
    $account = Invoke-Azure account show --output json | Out-String | ConvertFrom-Json
    if (Test-Group) { throw "There is a group $Name already. See: ./nova-demo.ps1 status" }
    Confirm-Size
    Write-Host "This makes one Windows server ($Size, $Location) in the subscription '$($account.name)'."
    Show-Price
    Write-Host 'Costs go on until you run: ./nova-demo.ps1 delete'
    if ((Read-Host 'Type yes to make it') -cne 'yes') { throw 'Nothing was made.' }
    try {
        Invoke-Azure group create --name $Name --location $Location --tags "purpose=$Mark" --output none
        Write-Host 'Choose the password of the Windows account on the server, novademo, when Azure asks.'
        Invoke-Azure vm create --resource-group $Name --name $Name --location $Location --size $Size `
            --image $Image --admin-username novademo --authentication-type password `
            --nsg "$Name-rules" --nsg-rule NONE --public-ip-sku Standard --storage-sku StandardSSD_LRS `
            --os-disk-delete-option Delete --nic-delete-option Delete --security-type TrustedLaunch `
            --enable-secure-boot true --enable-vtpm true --output none
        $open = Invoke-Azure network nsg rule list --resource-group $Name --nsg-name "$Name-rules" `
            --query "length([?access=='Allow' && direction=='Inbound'])" --output tsv
        if ($open -ne '0') { throw 'The server would take connections from outside.' }
        Invoke-Azure vm auto-shutdown --resource-group $Name --name $Name --time $ShutdownAt --output none
        Send-Release $release
    } catch {
        Write-Host 'It did not finish. What was made so far can cost money. Delete it: ./nova-demo.ps1 delete'
        throw
    }
    Write-Host "Done. Azure turns the server off each day at $ShutdownAt UTC. Go on with README.md."
}

function Get-Power {
    Invoke-Azure vm get-instance-view --resource-group $Name --name $Name `
        --query "instanceView.statuses[?starts_with(code, 'PowerState/')].displayStatus | [0]" --output tsv
}

function Show-All {
    Invoke-Azure resource list --resource-group $Name --query '[].{name:name, type:type}' --output table |
        Out-Host
}

function Invoke-Delete {
    Confirm-Group
    Write-Host 'This deletes all of these for good, with everything on the server:'
    Show-All
    if ((Read-Host 'Type delete to delete them') -cne 'delete') { throw 'Nothing was deleted.' }
    Invoke-Azure group delete --name $Name --yes --output none
    if (Test-Group) { throw 'It still exists, so it can still cost money. Look in the Azure portal.' }
    Write-Host 'Everything is deleted. Look at Cost Management in a day or two to be sure.'
}

switch ($Action) {
    'deploy' { Invoke-Deploy }
    'send' { $release = Get-Release; Confirm-Group; Send-Release $release }
    'status' {
        if (-not (Test-Group)) { Write-Host 'There is no demo. Nothing of it exists or costs money.'; break }
        Confirm-Group
        Write-Host 'These exist, and can cost money until you delete them:'
        Show-All
        Write-Host "The server: $(Get-Power)"
    }
    'stop' {
        Confirm-Group
        Invoke-Azure vm deallocate --resource-group $Name --name $Name --output none
        $power = Get-Power
        if ($power -ne 'VM deallocated') { throw "It still costs money. Azure says: $power" }
        Write-Host 'The server is off and costs nothing now. Its disk and address still do.'
    }
    'start' {
        Confirm-Group
        Invoke-Azure vm start --resource-group $Name --name $Name --output none
        Write-Host 'The server is on, and costs money again.'
    }
    'delete' { Invoke-Delete }
}

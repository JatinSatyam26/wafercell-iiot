# Create the Azure side of the edge-to-cloud link and write its keys into .env (never on screen).
#
#   az login                                   # once, in a browser (Azure for Students works)
#   .\tools\setup_azure.ps1 -Location northcentralus
#
# Creates (idempotent where Azure allows it):
#   resource group rg-wafercell, IoT Hub wafercell-hub-NNNN (F1, free: 8,000 messages a day, one per subscription)
#   device identities edge01 (the real cell) and sim01 (the simulator), each with its own SAS key
#   shared access policy ingest-read (ServiceConnect only: read device-to-cloud messages, nothing else)
#   consumer group ingest on the hub's built-in Event Hub-compatible endpoint
#   wafer images: storage account wafercellimgNNNN (private, no public blob access, TLS 1.2+) with the private
#   container wafer-images, linked to the hub's file upload (devices get 1-hour upload links through their own
#   identity, so the edge holds no storage credential), and a READ-ONLY container link for the dashboard and
#   the AI assistant (valid until -ReadExpiry)
# and writes AZURE_IOTHUB_HOST, AZURE_DEVICE_KEY_<DEVICE>, AZURE_EH_CONN, AZURE_EH_CONSUMER_GROUP,
# AZURE_IMG_BASE and AZURE_IMG_READ_SAS into .env.
# The hub's owner key is never used or stored.
# Student subscriptions only allow some regions: az policy assignment list shows them.
param(
    [string]$Location = "northcentralus",
    [string]$Group = "rg-wafercell",
    [string]$Hub = "",
    [string[]]$Devices = @("edge01", "sim01"),
    [string]$Storage = "",
    [string]$ReadExpiry = "2027-12-31T00:00Z"
)
$ErrorActionPreference = "Stop"
$az = (Get-Command az -ErrorAction SilentlyContinue).Source
if (-not $az) { $az = "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd" }
$repo = Split-Path -Parent $PSScriptRoot
$py = Join-Path $env:USERPROFILE "venvs\wafercell\Scripts\python.exe"

& $az extension add --name azure-iot --only-show-errors 2>$null
& $az provider register --namespace Microsoft.Devices --wait --only-show-errors
& $az group create -n $Group -l $Location -o none --only-show-errors
if (-not $Hub) {
    $Hub = & $az iot hub list -g $Group --query "[0].name" -o tsv --only-show-errors
    if (-not $Hub) { $Hub = "wafercell-hub-" + (Get-Random -Minimum 1000 -Maximum 9999) }
}
if (-not (& $az iot hub show -n $Hub --query name -o tsv --only-show-errors 2>$null)) {
    & $az iot hub create -g $Group -n $Hub --sku F1 --partition-count 2 -l $Location -o none --only-show-errors
}
# New hubs come with key (SAS) authentication switched off; devices here authenticate with their own key.
& $az iot hub update -n $Hub --set properties.disableLocalAuth=false -o none --only-show-errors
if (-not (& $az iot hub policy show --hub-name $Hub -n ingest-read --query keyName -o tsv --only-show-errors 2>$null)) {
    & $az iot hub policy create --hub-name $Hub -n ingest-read --permissions ServiceConnect -o none --only-show-errors
}
& $az iot hub consumer-group create --hub-name $Hub -n ingest -o none --only-show-errors 2>$null
Start-Sleep -Seconds 15
$vals = @{ "AZURE_IOTHUB_HOST" = "$Hub.azure-devices.net"; "AZURE_EH_CONSUMER_GROUP" = "ingest" }
foreach ($d in $Devices) {
    if (-not (& $az iot hub device-identity show -n $Hub -d $d --query deviceId -o tsv --only-show-errors 2>$null)) {
        & $az iot hub device-identity create -n $Hub -d $d --auth-method shared_private_key -o none --only-show-errors
    }
    $vals["AZURE_DEVICE_KEY_" + $d.ToUpper()] = & $az iot hub device-identity show -n $Hub -d $d `
        --query authentication.symmetricKey.primaryKey -o tsv --only-show-errors
}
$vals["AZURE_EH_CONN"] = & $az iot hub connection-string show -n $Hub --policy-name ingest-read --eh `
    --query connectionString -o tsv --only-show-errors

# wafer images: private Blob container, linked to the hub's file upload
& $az provider register --namespace Microsoft.Storage --wait --only-show-errors
if (-not $Storage) {
    $Storage = & $az storage account list -g $Group --query "[?starts_with(name, 'wafercellimg')] | [0].name" -o tsv --only-show-errors
    if (-not $Storage) { $Storage = "wafercellimg" + (Get-Random -Minimum 1000 -Maximum 9999) }
}
if (-not (& $az storage account show -n $Storage -g $Group --query name -o tsv --only-show-errors 2>$null)) {
    & $az storage account create -n $Storage -g $Group -l $Location --sku Standard_LRS --kind StorageV2 `
        --min-tls-version TLS1_2 --allow-blob-public-access false --https-only true -o none --only-show-errors
}
$conn = & $az storage account show-connection-string -n $Storage -g $Group --query connectionString -o tsv --only-show-errors
& $az storage container create -n wafer-images --public-access off --connection-string $conn -o none --only-show-errors
& $az iot hub update -n $Hub --fileupload-storage-connectionstring $conn --fileupload-storage-container-name wafer-images `
    --fileupload-sas-ttl 1 --fileupload-notifications true -o none --only-show-errors
$vals["AZURE_IMG_BASE"] = "https://$Storage.blob.core.windows.net/wafer-images"
$vals["AZURE_IMG_READ_SAS"] = & $az storage container generate-sas --name wafer-images --permissions r `
    --expiry $ReadExpiry --https-only --connection-string $conn -o tsv --only-show-errors
$conn = $null
$env:WAFERCELL_SET = ($vals | ConvertTo-Json -Compress)
& $py -c "import json, os, sys; sys.path.insert(0, r'$repo'); from wafercell.config import set_env; v = json.loads(os.environ['WAFERCELL_SET']); set_env(v); print('written to .env:', ', '.join(sorted(v)))"
Remove-Item Env:WAFERCELL_SET
Write-Host "IoT Hub $Hub ready: devices $($Devices -join ', '); ingest-read policy; consumer group ingest."
Write-Host "Images: private container wafer-images in $Storage, linked to the hub file upload; read-only link until $ReadExpiry."

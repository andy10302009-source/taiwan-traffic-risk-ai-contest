# Upload project to container via PSCP (requires VPN connected)
$ErrorActionPreference = "Stop"
$puttyDir = Join-Path $PSScriptRoot "putty"
$pscp = Join-Path $puttyDir "PSCP.EXE"
$plink = Join-Path $puttyDir "PLINK.EXE"
$hostIp = "172.16.1.87"
$port = 10022
$user = "root"
$pass = "12345678"
$localRoot = Split-Path $PSScriptRoot -Parent
$remoteDir = "/root/works/III_Demo"

Write-Host "Checking SSH reachability $hostIp`:$port ..."
$tcp = New-Object System.Net.Sockets.TcpClient
try {
  $iar = $tcp.BeginConnect($hostIp, $port, $null, $null)
  if (-not $iar.AsyncWaitHandle.WaitOne(5000, $false)) {
    throw "Cannot reach $hostIp`:$port. Connect SoftEther VPN first (vpn.2tvnow.com)."
  }
  $tcp.EndConnect($iar)
} finally { $tcp.Close() }

Write-Host "Creating remote dir $remoteDir"
& $plink -ssh -P $port -pw $pass -batch "${user}@${hostIp}" "mkdir -p $remoteDir"

# Exclude heavy / local-only paths
$exclude = @(
  ".venv", "__pycache__", ".git", "tools", "node_modules",
  "raw/vision_demo/_yt_raw", ".cursor"
)

$staging = Join-Path $env:TEMP "III_Demo_upload"
if (Test-Path $staging) { Remove-Item $staging -Recurse -Force }
New-Item -ItemType Directory -Path $staging | Out-Null

Write-Host "Staging from $localRoot ..."
robocopy $localRoot $staging /E /NFL /NDL /NJH /NJS /nc /ns /np `
  /XD .venv __pycache__ .git tools node_modules .cursor _yt_raw | Out-Null

Write-Host "Uploading via PSCP (may take a while) ..."
& $pscp -P $port -pw $pass -r "$staging\*" "${user}@${hostIp}:$remoteDir/"

Write-Host "Done. SSH: & `"$plink`" -ssh -P $port -pw $pass ${user}@${hostIp}"
Write-Host "On server, run app on :8888 so tunnel/public URL works."

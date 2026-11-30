# Deploy project to container after FortiClient VPN is connected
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

Write-Host "== Check SSH $hostIp`:$port =="
$tcp = New-Object System.Net.Sockets.TcpClient
try {
  $iar = $tcp.BeginConnect($hostIp, $port, $null, $null)
  if (-not $iar.AsyncWaitHandle.WaitOne(5000, $false)) {
    throw "VPN not connected / cannot reach $hostIp`:$port"
  }
  $tcp.EndConnect($iar)
} finally { $tcp.Close() }

Write-Host "== Prepare remote =="
& $plink -ssh -P $port -pw $pass -batch "${user}@${hostIp}" "mkdir -p $remoteDir && apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip >/tmp/apt.log 2>&1; echo APT_OK"

$staging = Join-Path $env:TEMP "III_Demo_upload"
if (Test-Path $staging) { Remove-Item $staging -Recurse -Force }
New-Item -ItemType Directory -Path $staging | Out-Null
Write-Host "== Stage files from $localRoot =="
robocopy $localRoot $staging /E /NFL /NDL /NJH /NJS /nc /ns /np `
  /XD .venv __pycache__ .git tools node_modules .cursor _yt_raw agent-tools | Out-Null

Write-Host "== Upload =="
& $pscp -P $port -pw $pass -r "$staging\*" "${user}@${hostIp}:$remoteDir/"

Write-Host "== Install & start on :8888 =="
$remoteCmd = @"
cd $remoteDir
python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
pkill -f 'uvicorn web.server:app' || true
nohup .venv/bin/uvicorn web.server:app --host 0.0.0.0 --port 8888 --root-path /III_Demo > /tmp/iii_demo.log 2>&1 &
sleep 2
ss -lntp | grep 8888 || netstat -lntp | grep 8888 || true
tail -n 20 /tmp/iii_demo.log || true
"@
& $plink -ssh -P $port -pw $pass -batch "${user}@${hostIp}" $remoteCmd

Write-Host ""
Write-Host "Public URL: https://ailtcui.2tvnow.com/III_Demo/"
Write-Host "Local tunnel (PuTTY L18087->8888): http://127.0.0.1:18087/III_Demo/"

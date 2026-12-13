# 安全更新外網站：先連 FortiClient VPN，再執行本檔。密碼於執行時輸入，不寫在檔案裡。
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$plink = Join-Path $PSScriptRoot 'putty\PLINK.EXE'
$pscp = Join-Path $PSScriptRoot 'putty\PSCP.EXE'
$python = Join-Path $root '.venv\Scripts\python.exe'
$hostIp = '172.16.1.87'
$port = 10022
$hostKey = 'SHA256:KtsXRO1KI5WL2/C5XUzHvDfPZ5fqo3XS4of+4EXffoI'
$target = "root@$hostIp"

function Assert-Ok([string]$step) {
  if ($LASTEXITCODE -ne 0) { throw "$step 失敗（代碼 $LASTEXITCODE）" }
}

$tcp = New-Object Net.Sockets.TcpClient
try {
  if (-not $tcp.ConnectAsync($hostIp, $port).Wait(5000)) { throw 'timeout' }
} catch {
  Write-Host '連不到伺服器，請先連上 FortiClient VPN 再執行一次。' -ForegroundColor Yellow
  exit 2
} finally { $tcp.Close() }

$work = Join-Path $env:TEMP ('traffic_release_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$pwFile = Join-Path $work 'pw'
try {
  $cred = Read-Host '伺服器 root 密碼' -AsSecureString
  $plain = [Net.NetworkCredential]::new('', $cred).Password
  [IO.File]::WriteAllText($pwFile, $plain)
  $plain = $null

  Write-Host '== 打包 =='
  $tar = Join-Path $work 'release.tar.gz'
  $sum = (& $python -X utf8 (Join-Path $PSScriptRoot 'pack_release.py') $tar | Select-Object -Last 1).Trim()
  Assert-Ok '打包'
  $sh = Join-Path $work 'remote_release.sh'
  $text = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'remote_release.sh')).Replace("`r`n", "`n")
  [IO.File]::WriteAllText($sh, $text, (New-Object Text.UTF8Encoding $false))

  Write-Host '== 上傳 =='
  & $pscp -batch -P $port -pwfile $pwFile -hostkey $hostKey $tar $sh "${target}:/tmp/"
  Assert-Ok '上傳'

  Write-Host '== 驗證並切換 =='
  & $plink -ssh -batch -P $port -pwfile $pwFile -hostkey $hostKey $target "bash /tmp/remote_release.sh /tmp/release.tar.gz $sum"
  Assert-Ok '遠端部署（線上已維持或退回原版）'
  Write-Host '完成：https://ailtcui.2tvnow.com/III_Demo/Andy/traffic/' -ForegroundColor Green
} finally {
  Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

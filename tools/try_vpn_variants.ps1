$vpncmd = 'C:\Program Files\SoftEther VPN Client\vpncmd_x64.exe'
function V([string[]]$a) { & $vpncmd /CLIENT localhost /CMD @a 2>&1 | Out-String }

# cleanup
$names = @('T1','T2','T3','T4','T5','T6')
foreach ($n in $names) { $null = V @('AccountDisconnect',$n); $null = V @('AccountDelete',$n) }

$tests = @(
  @{n='T1'; server='vpn.2tvnow.com:443'; hub='DEFAULT'; user='intern'; type='standard'},
  @{n='T2'; server='vpn.2tvnow.com:443'; hub='DEFAULT'; user='intern'; type='radius'},
  @{n='T3'; server='ailtcui.2tvnow.com:443'; hub='DEFAULT'; user='intern'; type='standard'},
  @{n='T4'; server='vpn.2tvnow.com:443'; hub='VPN'; user='intern@VPN'; type='standard'},
  @{n='T5'; server='vpn.2tvnow.com:443'; hub='DEFAULT'; user='Intern'; type='standard'},
  @{n='T6'; server='125.227.151.24:443'; hub='DEFAULT'; user='intern'; type='standard'}
)

foreach ($t in $tests) {
  Write-Host "`n===== $($t.n) server=$($t.server) hub=$($t.hub) user=$($t.user) type=$($t.type) ====="
  Write-Host (V @('AccountCreate',$t.n,"/SERVER:$($t.server)","/HUB:$($t.hub)","/USERNAME:$($t.user)",'/NICNAME:VPN'))
  Write-Host (V @('AccountPasswordSet',$t.n,"/PASSWORD:vpn@AI!!!","/TYPE:$($t.type)"))
  Write-Host (V @('AccountConnect',$t.n))
  Start-Sleep -Seconds 10
  $st = V @('AccountStatusGet',$t.n)
  Write-Host $st
  Write-Host (V @('AccountGet',$t.n))
  if ($st -match '已连接') { Write-Host 'SUCCESS'; exit 0 }
  $ip = Get-NetIPAddress -AddressFamily IPv4 -EA SilentlyContinue | Where-Object { $_.IPAddress -like '172.16.*' }
  if ($ip) { Write-Host "IP $($ip.IPAddress)"; exit 0 }
  $null = V @('AccountDisconnect',$t.n)
  Start-Sleep 1
  $null = V @('AccountDelete',$t.n)
}
Write-Host 'all failed'
exit 1

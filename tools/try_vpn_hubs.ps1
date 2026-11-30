$vpncmd = 'C:\Program Files\SoftEther VPN Client\vpncmd_x64.exe'
$hubs = @('VPN','AI','ailtc','AILTC','III','MAIN','HUB','DEFAULT','2tvnow','intern','SEC','LAB','DEFAULT')

function Invoke-VpnArgs([string[]]$argsList) {
  & $vpncmd /CLIENT localhost /CMD @argsList 2>&1 | Out-String
}

# cleanup any leftovers
$list = Invoke-VpnArgs @('AccountList')
Write-Host $list

foreach ($hub in $hubs) {
  $name = "H$hub"
  Write-Host "`n===== HUB=$hub name=$name ====="
  Write-Host (Invoke-VpnArgs @('AccountCreate', $name, "/SERVER:vpn.2tvnow.com:443", "/HUB:$hub", '/USERNAME:intern', '/NICNAME:VPN'))
  Write-Host (Invoke-VpnArgs @('AccountPasswordSet', $name, '/PASSWORD:vpn@AI!!!', '/TYPE:standard'))
  Write-Host (Invoke-VpnArgs @('AccountConnect', $name))
  Start-Sleep -Seconds 7
  $status = Invoke-VpnArgs @('AccountStatusGet', $name)
  Write-Host $status
  $list2 = Invoke-VpnArgs @('AccountList')
  Write-Host $list2

  if ($status -match '已连接' -or $status -match '连接完成' -or $list2 -match '已连接') {
    Write-Host ">>> SUCCESS hub=$hub"
    exit 0
  }
  $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -like '172.16.*' }
  if ($ip) {
    Write-Host ">>> GOT 172.16 IP: $($ip.IPAddress) hub=$hub"
    exit 0
  }

  Write-Host (Invoke-VpnArgs @('AccountDisconnect', $name))
  Start-Sleep -Seconds 1
  Write-Host (Invoke-VpnArgs @('AccountDelete', $name))
}
Write-Host 'No hub succeeded'
exit 1

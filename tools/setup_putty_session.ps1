# Create PuTTY saved session "All in One" under current user (no admin needed)
$puttyDir = Join-Path $PSScriptRoot "putty"
$puttyExe = Join-Path $puttyDir "PUTTY.EXE"
$session = "All in One"
$base = "HKCU:\Software\SimonTatham\PuTTY\Sessions\$session"

New-Item -Path $base -Force | Out-Null
Set-ItemProperty -Path $base -Name "HostName" -Value "172.16.1.87"
Set-ItemProperty -Path $base -Name "PortNumber" -Type DWord -Value 10022
Set-ItemProperty -Path $base -Name "Protocol" -Value "ssh"
Set-ItemProperty -Path $base -Name "UserName" -Value "root"
# Local tunnel: 18087 -> 127.0.0.1:8888
Set-ItemProperty -Path $base -Name "PortForwardings" -Value "L18087=127.0.0.1:8888"

Write-Host "PuTTY session saved: $session"
Write-Host "Launch: `"$puttyExe`" -load `"$session`""
Write-Host "Password: 12345678"
Write-Host "Keep the PuTTY window open (tunnel dies when it closes)."
Write-Host "VPN alone is not enough: host firewall blocks :8888; use L18087->127.0.0.1:8888."
Write-Host "After connect, open: http://127.0.0.1:18087/III_Demo/Andy/traffic/"

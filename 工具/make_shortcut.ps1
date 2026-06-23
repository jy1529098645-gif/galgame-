$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$lnk = $ws.CreateShortcut((Join-Path $desktop 'VN剧本工作室.lnk'))
$lnk.TargetPath = 'H:\小说\启动剧本工作室.bat'
$lnk.WorkingDirectory = 'H:\小说'
$lnk.IconLocation = 'C:\Windows\System32\shell32.dll,167'
$lnk.Save()
Write-Output 'OK'

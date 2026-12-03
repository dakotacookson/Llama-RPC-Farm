param(
  [string]$Version = "latest",
  [string]$Dest = "$env:LOCALAPPDATA\Programs\Harness"
)
$ErrorActionPreference = "Stop"
$Repo = if ($env:HARNESS_REPO) { $env:HARNESS_REPO } else { "dakotacookson/Llama-RPC-Farm" }
$Asset = "harness-windows-amd64.exe"
if ($Version -eq "latest") {
  $Rel = Invoke-RestMethod "https://api.github.com/repos/$Repo/releases/latest"
  $Entry = $Rel.assets | Where-Object { $_.name -eq $Asset } | Select-Object -First 1
  if (-not $Entry) { throw "could not find $Asset in the latest release" }
  $Url = $Entry.browser_download_url
} else {
  $Url = "https://github.com/$Repo/releases/download/release-$Version/$Asset"
}
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$Out = Join-Path $Dest "harness.exe"
$Alias = Join-Path $Dest "lrf.exe"
Write-Host "Downloading $Asset..."
Invoke-WebRequest -Uri $Url -OutFile $Out
Copy-Item -Force $Out $Alias
Write-Host "Installed $Out (alias: lrf)"
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($UserPath -split ';') -notcontains $Dest) {
  [Environment]::SetEnvironmentVariable("Path", "$UserPath;$Dest", "User")
  Write-Host "Added $Dest to your user PATH (open a new terminal)."
}

# Builds the single-file download: release\dpa-<version>-docker.tar.gz
# It is a Docker image archive (app + complete source code under /app/source).
# Usage: powershell -ExecutionPolicy Bypass -File build-release.ps1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$version = (Select-String -Path backend\app\config.py -Pattern 'VERSION = "([^"]+)"').Matches[0].Groups[1].Value
$tag = "dpa:$version"
docker build -t $tag -t dpa:latest .
if ($LASTEXITCODE -ne 0) { throw 'docker build failed' }
New-Item -ItemType Directory -Force release | Out-Null
$tar = "release\dpa-$version-docker.tar"
docker save -o $tar $tag dpa:latest
if ($LASTEXITCODE -ne 0) { throw 'docker save failed' }
# gzip the archive (docker load and Portainer's image import both accept .tar.gz)
$in = [IO.File]::OpenRead($tar); $out = [IO.File]::Create("$tar.gz")
$gz = New-Object IO.Compression.GZipStream($out, [IO.Compression.CompressionLevel]::Optimal)
$in.CopyTo($gz); $gz.Dispose(); $in.Dispose(); Remove-Item $tar
$hash = (Get-FileHash "$tar.gz" -Algorithm SHA256).Hash.ToLower()
"$hash  dpa-$version-docker.tar.gz" | Set-Content "$tar.gz.sha256" -Encoding ascii
Write-Host "Created $tar.gz ($([math]::Round((Get-Item "$tar.gz").Length / 1MB, 1)) MB)"
Write-Host "SHA-256: $hash"

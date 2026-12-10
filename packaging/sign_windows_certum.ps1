<#
.SYNOPSIS
  Unattended Authenticode signing of Windows PE binaries (.exe/.dll) using Certum SimplySign Cloud (`ssign`)
  followed by strict Microsoft Windows SDK `signtool verify /pa /tw /v` and thumbprint verification.

.DESCRIPTION
  Reads `CERTUM_EMAIL`, `CERTUM_OTP` (or `CERTUM_OTP_URI`), and optional `CERTUM_CERT_SHA1` from environment
  variables only (never accepts secrets as CLI arguments). Skips signing if `CERTUM_EMAIL` or OTP is empty.
#>
param(
  [Parameter(Mandatory = $true, Position = 0, ValueFromRemainingArguments = $true)]
  [string[]]$Files,
  [string]$ProductName = "Mediar",
  [string]$ProductUrl = "https://mediar.wukonai.cn",
  [string]$ExpectedSha1 = $env:CERTUM_CERT_SHA1
)

$ErrorActionPreference = "Stop"

$Email = $env:CERTUM_EMAIL
$Otp = if ($env:CERTUM_OTP) { $env:CERTUM_OTP } else { $env:CERTUM_OTP_URI }
if ([string]::IsNullOrWhiteSpace($Email) -or [string]::IsNullOrWhiteSpace($Otp)) {
  Write-Host "Certum signing credentials not configured; skipping Windows Authenticode signing."
  exit 0
}

$ResolvedFiles = @()
foreach ($Pattern in $Files) {
  $Matched = Get-Item -Path $Pattern -ErrorAction SilentlyContinue
  if (-not $Matched) { throw "Target file not found for signing: $Pattern" }
  $ResolvedFiles += $Matched.FullName
}

$SsignVersion = "v0.1.12"
$SsignUrl = "https://github.com/Le-Syl21/ssign/releases/download/$SsignVersion/ssign-windows-x86_64.zip"
$SsignZipSha256 = "3f0b435fc705d3ab9009633abb7ea08f8975decafcf36d704c0f0a12efc461e7"
$WorkRoot = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [System.IO.Path]::GetTempPath() }
$BinDir = Join-Path $WorkRoot "ssign-$SsignVersion"
$SsignExe = Join-Path $BinDir "ssign.exe"

if (-not (Test-Path -LiteralPath $SsignExe)) {
  $ZipPath = Join-Path $WorkRoot "ssign-$SsignVersion.zip"
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  Invoke-WebRequest -Uri $SsignUrl -OutFile $ZipPath -UseBasicParsing
  $GotHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ZipPath).Hash.ToLowerInvariant()
  if ($GotHash -ne $SsignZipSha256) {
    Remove-Item -LiteralPath $ZipPath -Force -ErrorAction SilentlyContinue
    throw "ssign archive SHA-256 mismatch: expected $SsignZipSha256, got $GotHash"
  }
  New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
  Expand-Archive -LiteralPath $ZipPath -DestinationPath $BinDir -Force
  Remove-Item -LiteralPath $ZipPath -Force -ErrorAction SilentlyContinue
  if (-not (Test-Path -LiteralPath $SsignExe)) {
    $Found = Get-ChildItem -Path $BinDir -Recurse -Filter "ssign.exe" | Select-Object -First 1 -ExpandProperty FullName
    if (-not $Found) { throw "ssign.exe not found inside archive" }
    $SsignExe = $Found
  }
}

# Avoid landing on the final seconds of a 30-second TOTP window.
$StepRem = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() % 30
if ($StepRem -ge 26) {
  $WaitSec = 31 - $StepRem
  Write-Host "Waiting ${WaitSec}s for fresh 30-second TOTP window..."
  Start-Sleep -Seconds $WaitSec
}

$env:CERTUM_EMAIL = $Email
$env:CERTUM_OTP = $Otp

function Invoke-SsignWithTimestamp([string]$TsUrl) {
  $Output = & $SsignExe --timestamp-url $TsUrl --name $ProductName --url $ProductUrl @ResolvedFiles 2>&1
  $ExitCode = $LASTEXITCODE
  foreach ($Line in $Output) { Write-Host $Line }
  return [PSCustomObject]@{ ExitCode = $ExitCode; Text = ($Output -join "`n") }
}

$Res = Invoke-SsignWithTimestamp "http://time.certum.pl/"
if ($Res.ExitCode -ne 0) {
  # Never retry auth/OTP failures to avoid locking the Certum account; only fall back on timestamp/network errors.
  if ($Res.Text -match "timestamp|timed out|timeout|502|503|504|connection|dns|reset") {
    Write-Warning "Primary Certum timestamp failed; retrying with DigiCert RFC3161 timestamp..."
    $StepRem2 = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() % 30
    if ($StepRem2 -ge 25) { Start-Sleep -Seconds (31 - $StepRem2) }
    $Res = Invoke-SsignWithTimestamp "http://timestamp.digicert.com"
  }
  if ($Res.ExitCode -ne 0) {
    throw "ssign failed with exit code $($Res.ExitCode)"
  }
}

$SignTool = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
  Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
if (-not $SignTool) {
  throw "Microsoft Windows SDK x64 signtool.exe not found for verification"
}

foreach ($File in $ResolvedFiles) {
  & $SignTool verify /pa /tw /v $File
  if ($LASTEXITCODE -ne 0) { throw "signtool verify /pa /tw failed for $File" }
  $Sig = Get-AuthenticodeSignature -LiteralPath $File
  if ($Sig.Status -ne 'Valid') {
    throw "Get-AuthenticodeSignature status is '$($Sig.Status)' for $File"
  }
  if (-not [string]::IsNullOrWhiteSpace($ExpectedSha1)) {
    $NormWant = ($ExpectedSha1 -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
    $NormGot = ($Sig.SignerCertificate.Thumbprint -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
    if ($NormGot -ne $NormWant) {
      throw "Certificate thumbprint mismatch for ${File}: expected $NormWant, got $NormGot"
    }
  }
  Write-Host "Verified Authenticode signature on $File ($($Sig.SignerCertificate.Subject))"
}

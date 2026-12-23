[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [ValidateSet('install', 'restore')]
  [string] $Action,

  [Parameter(Mandatory = $true)]
  [string] $AppRoot,

  [Parameter(Mandatory = $true)]
  [string] $BackupRoot,

  [Parameter(Mandatory = $true)]
  [string] $HostManifest,

  [string] $PackageRoot
)

$ErrorActionPreference = 'Stop'

function Get-SafeRelativePath([string] $Value) {
  if ([string]::IsNullOrWhiteSpace($Value) -or [IO.Path]::IsPathRooted($Value) -or
      $Value.Contains(':') -or $Value.Contains("`0")) {
    throw "Unsafe manifest path: '$Value'"
  }
  $parts = $Value.Replace('\', '/').Split('/')
  $invalidParts = @($parts | Where-Object { $_ -in @('', '.', '..') })
  if ($parts.Count -eq 0 -or $invalidParts.Count -gt 0) {
    throw "Unsafe manifest path: '$Value'"
  }
  return [IO.Path]::Combine([string[]]$parts)
}

function Join-SafeRoot([string] $Root, [string] $Relative) {
  $fullRoot = [IO.Path]::GetFullPath($Root).TrimEnd([IO.Path]::DirectorySeparatorChar,
                                                     [IO.Path]::AltDirectorySeparatorChar)
  $full = [IO.Path]::GetFullPath((Join-Path $fullRoot (Get-SafeRelativePath $Relative)))
  $prefix = $fullRoot + [IO.Path]::DirectorySeparatorChar
  if (-not $full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Manifest path escapes root: '$Relative'"
  }
  return $full
}

function Get-Hash([string] $Path) {
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Required file is missing: $Path" }
  return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Assert-Hash([string] $Path, [string] $Expected, [string] $Label) {
  $actual = Get-Hash $Path
  if ($actual -ne $Expected.ToLowerInvariant()) {
    throw "$Label hash mismatch at '$Path': expected $Expected, got $actual"
  }
}

function Assert-HostUnchanged($Manifest, [string] $Root) {
  foreach ($group in @('executables', 'dependencies')) {
    if ($null -eq $Manifest.$group) { throw "Host manifest '$group' must be a list" }
    foreach ($item in $Manifest.$group) {
      Assert-Hash (Join-SafeRoot $Root $item.path) $item.sha256 $group
    }
  }
}

function Get-Pair($Manifest, [string] $State) {
  $pair = $Manifest.pair.$State
  if ($null -eq $pair -or $null -eq $pair.core -or $null -eq $pair.colorin) {
    throw "Host manifest pair.$State must declare core and colorin"
  }
  foreach ($name in @('core', 'colorin')) {
    if ($pair.$name.sha256 -notmatch '^[0-9a-fA-F]{64}$') {
      throw "Host manifest pair.$State.$name has an invalid sha256"
    }
    [void](Get-SafeRelativePath $pair.$name.path)
  }
  return $pair
}

function Test-Pair($Root, $Pair) {
  foreach ($name in @('core', 'colorin')) {
    try {
      Assert-Hash (Join-SafeRoot $Root $Pair.$name.path) $Pair.$name.sha256 $name
    } catch {
      return $false
    }
  }
  return $true
}

function Get-PairState($Root, $Original, $Promoted) {
  $isOriginal = Test-Pair $Root $Original
  $isPromoted = Test-Pair $Root $Promoted
  if ($isOriginal -and -not $isPromoted) { return 'original' }
  if ($isPromoted -and -not $isOriginal) { return 'promoted' }
  if ($isOriginal -and $isPromoted) { throw 'Original and promoted hashes are indistinguishable in host manifest' }
  throw 'Application has a mixed or unknown library pair; no files changed'
}

function Assert-Package($Root, $Manifest, $Promoted) {
  $packageManifestPath = Join-Path $Root 'PACKAGE_MANIFEST.json'
  $packageManifest = Get-Content -LiteralPath $packageManifestPath -Raw | ConvertFrom-Json
  if ($packageManifest.schema_version -ne 1) { throw 'Unsupported package manifest schema' }
  foreach ($name in @('core', 'colorin')) {
    $item = $packageManifest.files.$name
    if ($null -eq $item -or $item.path -ne $Promoted.$name.path -or
        $item.sha256.ToLowerInvariant() -ne $Promoted.$name.sha256.ToLowerInvariant()) {
      throw "Package $name path/hash does not match the declared host pair"
    }
    Assert-Hash (Join-SafeRoot $Root $item.path) $item.sha256 "package $name"
  }
  return $packageManifestPath
}

function Assert-Qualification($Manifest, [string] $ManifestPath, [string] $PackageManifestPath) {
  $qualification = $Manifest.qualification
  if ($null -eq $qualification -or $qualification.status -ne 'qualified') {
    $status = if ($null -eq $qualification) { 'missing' } else { $qualification.status }
    throw "Host/package combination is not qualified for installation (status: $status)"
  }
  if ($qualification.host_id -ne $Manifest.host_id) {
    throw 'Qualification host_id does not match this host manifest'
  }
  if ($qualification.package_manifest_sha256 -notmatch '^[0-9a-fA-F]{64}$') {
    throw 'Qualified host manifest must bind a package manifest SHA-256'
  }
  Assert-Hash $PackageManifestPath $qualification.package_manifest_sha256 'qualified package manifest'
  $evidenceRoot = Split-Path -Parent ([IO.Path]::GetFullPath($ManifestPath))
  foreach ($check in @('loader', 'cli', 'gui')) {
    $record = $qualification.evidence.$check
    if ($null -eq $record -or $record.result -ne 'pass') {
      throw "Qualification evidence must include a passing $check record"
    }
    Assert-Hash (Join-SafeRoot $evidenceRoot $record.path) $record.sha256 "qualification $check evidence"
  }
}

function Assert-Backup($Root, $Original) {
  $backupManifestPath = Join-Path $Root 'backup-manifest.json'
  if (-not (Test-Path -LiteralPath $backupManifestPath -PathType Leaf)) {
    throw "External original-pair backup is missing: $Root"
  }
  $prior = Get-Content -LiteralPath $backupManifestPath -Raw | ConvertFrom-Json
  if ($prior.schema_version -ne 1) { throw 'Unsupported external backup manifest' }
  foreach ($name in @('core', 'colorin')) {
    if ($prior.original.$name.path -ne $Original.$name.path -or
        $prior.original.$name.sha256.ToLowerInvariant() -ne $Original.$name.sha256.ToLowerInvariant()) {
      throw 'Existing external backup does not match the selected original pair'
    }
    Assert-Hash (Join-SafeRoot $Root $Original.$name.path) $Original.$name.sha256 "backup $name"
  }
  $expected = @('backup-manifest.json') + @(
    (Get-SafeRelativePath $Original.core.path).Replace('\', '/'),
    (Get-SafeRelativePath $Original.colorin.path).Replace('\', '/')
  )
  $found = @(Get-ChildItem -LiteralPath $Root -File -Recurse | ForEach-Object {
    $base = $Root.TrimEnd('\', '/')
    $_.FullName.Substring($base.Length + 1).Replace('\', '/')
  })
  if (@(Compare-Object ($expected | Sort-Object) ($found | Sort-Object)).Count -ne 0) {
    throw 'External backup contains unexpected files'
  }
}

function Save-Backup($Root, $Backup, $Original) {
  New-Item -ItemType Directory -Path $Backup -Force | Out-Null
  try {
    foreach ($name in @('core', 'colorin')) {
      $item = $Original.$name
      $from = Join-SafeRoot $Root $item.path
      $to = Join-SafeRoot $Backup $item.path
      New-Item -ItemType Directory -Path (Split-Path -Parent $to) -Force | Out-Null
      Copy-Item -LiteralPath $from -Destination $to
      Assert-Hash $to $item.sha256 "backup $name"
    }
    @{ schema_version = 1; original = $Original } |
      ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $Backup 'backup-manifest.json') -Encoding utf8
  } catch {
    Remove-Item -LiteralPath $Backup -Recurse -Force -ErrorAction SilentlyContinue
    throw
  }
}

function Replace-Pair($DestinationRoot, $SourceRoot, $Pair, $Original, $Promoted,
                      [string] $ExpectedState) {
  $saved = @{}
  $savedHashes = @{}
  $temporaries = @{}
  $scratch = @()
  $replaced = @{}
  $preserveSnapshots = $false
  try {
    foreach ($name in @('core', 'colorin')) {
      $to = Join-SafeRoot $DestinationRoot $Pair.$name.path
      $from = Join-SafeRoot $SourceRoot $Pair.$name.path
      if (-not (Test-Path -LiteralPath $from -PathType Leaf)) { throw "Replacement file is missing: $from" }
      New-Item -ItemType Directory -Path (Split-Path -Parent $to) -Force | Out-Null
      $tmp = Join-Path (Split-Path -Parent $to) ('.nikon-pair-' + [guid]::NewGuid().ToString('N') + '.tmp')
      $temporaries[$name] = $tmp
      $scratch += $tmp
      Copy-Item -LiteralPath $from -Destination $tmp
      Assert-Hash $tmp $Pair.$name.sha256 "replacement $name"
      if (Test-Path -LiteralPath $to -PathType Leaf) {
        $snapshot = Join-Path (Split-Path -Parent $to) ('.nikon-pair-before-' + [guid]::NewGuid().ToString('N') + '.tmp')
        $scratch += $snapshot
        Copy-Item -LiteralPath $to -Destination $snapshot
        $saved[$name] = $snapshot
        $savedHashes[$name] = Get-Hash $snapshot
      } else {
        $saved[$name] = $null
      }
    }
    foreach ($name in @('core', 'colorin')) {
      $to = Join-SafeRoot $DestinationRoot $Pair.$name.path
      Move-Item -LiteralPath $temporaries[$name] -Destination $to -Force
      $replaced[$name] = $true
    }
    foreach ($name in @('core', 'colorin')) {
      Assert-Hash (Join-SafeRoot $DestinationRoot $Pair.$name.path) $Pair.$name.sha256 "installed $name"
    }
    if ((Get-PairState $DestinationRoot $Original $Promoted) -ne $ExpectedState) {
      throw "$ExpectedState pair did not verify after replacement"
    }
  } catch {
    $rollbackErrors = @()
    foreach ($name in $saved.Keys) {
      $to = Join-SafeRoot $DestinationRoot $Pair.$name.path
      try {
        if (-not $replaced.ContainsKey($name)) {
          if ($null -ne $saved[$name]) { Assert-Hash $to $savedHashes[$name] "unchanged after failed replacement $name" }
          continue
        }
        if ($null -eq $saved[$name]) {
          if (Test-Path -LiteralPath $to -PathType Leaf) { Remove-Item -LiteralPath $to -Force }
        } else {
          Move-Item -LiteralPath $saved[$name] -Destination $to -Force
          Assert-Hash $to $savedHashes[$name] "rolled back $name"
        }
      } catch {
        $recovery = if ($null -eq $saved[$name]) { 'no prior file' } else { $saved[$name] }
        $rollbackErrors += "$name`: $($_.Exception.Message) (recovery copy: $recovery)"
      }
    }
    if ($rollbackErrors.Count -gt 0) {
      $preserveSnapshots = $true
      throw "Pair replacement failed and rollback verification failed: $($rollbackErrors -join '; ')"
    }
    throw
  } finally {
    $retained = @()
    if ($preserveSnapshots) { $retained = @($saved.Values | Where-Object { $null -ne $_ }) }
    $cleanup = @($scratch | Where-Object { $_ -notin $retained })
    foreach ($tmp in $cleanup) {
      if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    }
  }
}

try {
  $app = (Resolve-Path -LiteralPath $AppRoot).ProviderPath
  $app = [IO.Path]::GetFullPath($app).TrimEnd([IO.Path]::DirectorySeparatorChar)
  $backup = [IO.Path]::GetFullPath($BackupRoot).TrimEnd([IO.Path]::DirectorySeparatorChar)
  if ($backup.Equals($app, [StringComparison]::OrdinalIgnoreCase) -or
      $backup.StartsWith($app + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'BackupRoot must be outside AppRoot and its loader paths'
  }
  $manifest = Get-Content -LiteralPath $HostManifest -Raw | ConvertFrom-Json
  if ($manifest.schema_version -ne 1 -or [string]::IsNullOrWhiteSpace($manifest.host_id)) {
    throw 'Unsupported exact-host manifest'
  }
  $original = Get-Pair $manifest 'original'
  $promoted = Get-Pair $manifest 'promoted'
  Assert-HostUnchanged $manifest $app
  $state = Get-PairState $app $original $promoted

  if ($Action -eq 'install') {
    if ([string]::IsNullOrWhiteSpace($PackageRoot)) { throw 'PackageRoot is required for install' }
    $package = (Resolve-Path -LiteralPath $PackageRoot).ProviderPath
    $packageManifestPath = Assert-Package $package $manifest $promoted
    Assert-Qualification $manifest $HostManifest $packageManifestPath
    if ($state -eq 'promoted') {
      Assert-Backup $backup $original
      Write-Output 'Matching pair already installed; exact external backup verified.'
      exit 0
    }
    if (Test-Path -LiteralPath $backup) { Assert-Backup $backup $original }
    else { Save-Backup $app $backup $original }
    Replace-Pair $app $package $promoted $original $promoted 'promoted'
    Write-Output 'Installed qualified exact-host colorin/core pair; executables and dependencies verified unchanged.'
    exit 0
  }

  Assert-Backup $backup $original
  if ($state -eq 'original') {
    Write-Output 'Original pair already restored; external backup verified.'
    exit 0
  }
  Replace-Pair $app $backup $original $original $promoted 'original'
  Write-Output 'Restored exact original pair; executables and dependencies verified unchanged.'
  exit 0
} catch {
  [Console]::Error.WriteLine("install.ps1: refused: $($_.Exception.Message)")
  exit 2
}

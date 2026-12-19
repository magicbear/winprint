# Run as the Windows user whose printers should be available.
[CmdletBinding()]
param([switch]$SkipFirewall)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
function Get-WinPrintSetting([string]$Name, [string]$Default) {
    $value = [Environment]::GetEnvironmentVariable($Name, "User")
    if (-not $value) { $value = [Environment]::GetEnvironmentVariable($Name, "Process") }
    if ($value) { return $value }
    return $Default
}

function Get-WinPrintPort([string]$Name, [string]$Default) {
    $number = 0
    if (-not [int]::TryParse((Get-WinPrintSetting $Name $Default), [ref]$number) -or
        $number -lt 1 -or $number -gt 65535) {
        throw "$Name must be between 1 and 65535."
    }
    return $number
}

$port = Get-WinPrintPort "WINPRINT_PORT" "8000"
$ippPort = Get-WinPrintPort "WINPRINT_IPP_PORT" "8631"
$ippEnabled = (Get-WinPrintSetting "WINPRINT_IPP_ENABLED" "0").Trim() -match "^(1|true|yes|on)$"
if ($ippEnabled -and $port -eq $ippPort) { throw "Web and IPP ports must be different." }

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run PowerShell elevated as the printing user to register the logon task."
}

function Find-Python {
    foreach ($rootKey in @("HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore",
                           "HKLM:\Software\WOW6432Node\Python\PythonCore")) {
        foreach ($entry in (Get-ChildItem $rootKey -ErrorAction SilentlyContinue | Sort-Object PSChildName -Descending)) {
            $path = Get-Item (Join-Path $entry.PSPath "InstallPath") -ErrorAction SilentlyContinue
            if (-not $path) { continue }
            $exe = $path.GetValue("ExecutablePath")
            if (-not $exe -and $path.GetValue("")) { $exe = Join-Path ($path.GetValue("")) "python.exe" }
            if ($exe -and (Test-Path -LiteralPath $exe)) {
                & $exe -c "import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 11))"
                if ($LASTEXITCODE -eq 0) { return $exe }
            }
        }
    }
    $command = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($command -and $command.Source.IndexOf('\WindowsApps\', [StringComparison]::OrdinalIgnoreCase) -lt 0) {
        & $command.Source -c "import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 11))"
        if ($LASTEXITCODE -eq 0) { return $command.Source }
    }
    return $null
}

function Install-Python {
    # Full, per-user Python includes venv and pip. WindowsApps aliases are not installations.
    $version = "3.14.11"
    $arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    switch ($arch) {
        "AMD64" {
            $suffix = "-amd64"
            $hash = "6151191bc5710e215e92edd214056313415330105e563c8028b78054539dabae"
        }
        "ARM64" {
            $suffix = "-arm64"
            $hash = "8cdefcf24ce2315a4c36d39a635fa89662d361abcf8a4f9409b45643d5e2742e"
        }
        "x86" {
            $suffix = ""
            $hash = "b25337568e107d111c8129b66fb1fb2f264e45149dc4979da00c3212eb670577"
        }
        default { throw "Unsupported Windows architecture: $arch" }
    }
    $fileName = "python-$version$suffix.exe"
    $target = Join-Path $env:LOCALAPPDATA "Programs\Python\Python314"
    $installer = Join-Path ([IO.Path]::GetTempPath()) ("winprint-python-" + [guid]::NewGuid() + ".exe")
    $oldProgress = $ProgressPreference
    try {
        $ProgressPreference = "SilentlyContinue"
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/$version/$fileName" -OutFile $installer
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash -ine $hash) {
            throw "Python installer SHA-256 verification failed."
        }
        $arguments = '/quiet InstallAllUsers=0 Include_launcher=0 Include_pip=1 Include_test=0 PrependPath=0 TargetDir="' + $target + '"'
        $process = Start-Process -FilePath $installer -ArgumentList $arguments -Wait -PassThru
        if ($process.ExitCode -notin @(0, 3010)) { throw "Python installer failed ($($process.ExitCode))." }
        $exe = Join-Path $target "python.exe"
        if (-not (Test-Path -LiteralPath $exe)) { throw "Python interpreter was not installed." }
        return $exe
    } finally {
        $ProgressPreference = $oldProgress
        Remove-Item -LiteralPath $installer -ErrorAction SilentlyContinue
    }
}

$taskName = "winprint-web-$($identity.User.Value)"
$previous = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
$wasRunning = $previous -and $previous.State -eq "Running"
if ($wasRunning) {
    Stop-ScheduledTask -TaskName $taskName
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ((Get-ScheduledTask -TaskName $taskName).State -eq "Running") {
        if ([DateTime]::UtcNow -gt $deadline) { throw "Previous winprint-web task did not stop." }
        Start-Sleep -Milliseconds 250
    }
}

$venv = Join-Path $root ".venv"
$python = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    $runtime = Find-Python
    if (-not $runtime) { $runtime = Install-Python }
    & $runtime -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}
& $python -m pip install -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Could not install dependencies." }

$pythonw = Join-Path $venv "Scripts\pythonw.exe"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m server.app" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
$taskUser = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Principal $taskUser -Settings $settings -Force | Out-Null

if (-not $SkipFirewall) {
    $remoteAddresses = @((Get-WinPrintSetting "WINPRINT_FIREWALL_REMOTE_ADDRESS" "LocalSubnet") -split "," |
        ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($remoteAddresses.Count -eq 0) { throw "Firewall remote address list cannot be empty." }
    $ruleName = "$taskName-inbound"
    Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -Name $ruleName -DisplayName "winprint-web TCP $port" -Direction Inbound `
        -Action Allow -Protocol TCP -LocalPort $port -Profile Any -RemoteAddress $remoteAddresses | Out-Null

    foreach ($name in @("$taskName-ipp-inbound", "$taskName-mdns-inbound")) {
        Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }
    if ($ippEnabled) {
        New-NetFirewallRule -Name "$taskName-ipp-inbound" -DisplayName "winprint-web IPP TCP $ippPort" -Direction Inbound `
            -Action Allow -Protocol TCP -LocalPort $ippPort -Profile Any -RemoteAddress $remoteAddresses | Out-Null
        New-NetFirewallRule -Name "$taskName-mdns-inbound" -DisplayName "winprint-web mDNS UDP 5353" -Direction Inbound `
            -Action Allow -Protocol UDP -LocalPort 5353 -Profile Any -RemoteAddress $remoteAddresses | Out-Null
    }
}

if ($wasRunning) { Start-ScheduledTask -TaskName $taskName }

Write-Host "Installed task $taskName. It starts when $($identity.Name) logs on."
Write-Host "To start it now: Start-ScheduledTask -TaskName '$taskName'"

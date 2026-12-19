# Run as the same Windows account used to install winprint-web.
[CmdletBinding()]
param([switch]$SkipFirewall)

$ErrorActionPreference = "Stop"
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run elevated as the printing user to remove the logon task."
}

$taskName = "winprint-web-$($identity.User.Value)"
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task) {
    if ($task.State -eq "Running") { Stop-ScheduledTask -TaskName $taskName }
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}
if (-not $SkipFirewall) {
    foreach ($name in @("$taskName-inbound", "$taskName-ipp-inbound", "$taskName-mdns-inbound")) {
        Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }
}
Write-Host "Removed winprint-web startup registration. Project files, data, environment and Python were preserved."

$ErrorActionPreference = "Stop"

$agentDir = [IO.Path]::GetFullPath((Join-Path $env:ProgramData "MONTORCO-Agent"))
$agentScript = Join-Path $agentDir "remote_agent.py"
$pidFile = Join-Path $agentDir "agent.pid"
$taskName = "MONTORCO CO2 Agent"

Write-Host "Stopping agent processes..."
$processIds = @()
$escapedDir = [regex]::Escape($agentDir)
$processes = Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and
    $_.CommandLine -match '(?i)remote_agent\.py' -and
    $_.CommandLine -match $escapedDir
}
$processIds += $processes.ProcessId

if (Test-Path -LiteralPath $pidFile) {
    $savedPid = Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($savedPid -match '^\d+$' -and $processes.ProcessId -contains [int]$savedPid) {
        $processIds += [int]$savedPid
    }
}
$processIds = @($processIds | Sort-Object -Unique)

foreach ($processId in $processIds) {
    Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
}

Start-Sleep -Milliseconds 500
foreach ($processId in $processIds) {
    if (Get-Process -Id $processId -ErrorAction SilentlyContinue) {
        Write-Warning "Could not stop process $processId. Close it manually and run the uninstaller again."
        exit 1
    }
}

if ($processIds.Count -eq 0) {
    Write-Host "No running agent processes found."
} else {
    Write-Host "Stopped agent processes: $($processIds -join ', ')"
}

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "Removed the agent startup task."
}

if (Test-Path -LiteralPath $agentDir) {
    Remove-Item -LiteralPath $agentDir -Recurse -Force -ErrorAction Stop
    Write-Host "Removed the agent folder: $agentDir"
} else {
    Write-Host "The agent folder is already absent."
}

Write-Host "Agent files and startup task removed."

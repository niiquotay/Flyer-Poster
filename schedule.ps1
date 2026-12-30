param(
  [ValidateRange(0, 24)]
  [int]$IntervalHours = 0,
  [string]$EndDate,
  [switch]$Stop
)

$ErrorActionPreference = "Stop"

if ($Stop) {
  $task = Get-ScheduledTask -TaskName "FlyerPoster" -ErrorAction SilentlyContinue
  if ($task -and $task.State -ne "Disabled") {
    Disable-ScheduledTask -TaskName "FlyerPoster" | Out-Null
  }
  Write-Host "Automated posting stopped. An in-progress post is not interrupted."
  return
}

$python = Join-Path $PSScriptRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $python)) { throw "Run setup.ps1 first." }
$action   = New-ScheduledTaskAction -Execute $python -Argument "poster.py" -WorkingDirectory $PSScriptRoot
if ($IntervalHours -eq 0) {
  $triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "09:00"),
    (New-ScheduledTaskTrigger -Daily -At "18:00")
  )
  # A saved dashboard schedule would otherwise override these times
  Remove-Item (Join-Path $PSScriptRoot "dashboard-schedule.json") -ErrorAction SilentlyContinue
  Write-Host "Scheduled for 09:00 and 18:00."
} else {
  if ($IntervalHours -lt 6) { throw "Automated posting must be at least 6 hours apart." }
  if ([string]::IsNullOrWhiteSpace($EndDate)) { throw "Choose an end date for the schedule." }
  try {
    $lastDate = [DateTime]::ParseExact(
      $EndDate, "yyyy-MM-dd", [Globalization.CultureInfo]::InvariantCulture
    ).Date.AddDays(1).AddTicks(-1)
  } catch {
    throw "End date must use YYYY-MM-DD format."
  }
  $now = Get-Date
  $intervalMinutes = $IntervalHours * 60
  $periods = [Math]::Ceiling($now.TimeOfDay.TotalMinutes / $intervalMinutes)
  $firstRun = $now.Date.AddMinutes($periods * $intervalMinutes)
  if ($firstRun -le $now) { $firstRun = $firstRun.AddHours($IntervalHours) }
  if ($firstRun -gt $lastDate) { throw "The end date must include at least one scheduled run." }
  $duration = $lastDate - $firstRun
  $trigger = New-ScheduledTaskTrigger -Once -At $firstRun `
    -RepetitionInterval (New-TimeSpan -Hours $IntervalHours) `
    -RepetitionDuration $duration
  $triggers = @($trigger)
  Write-Host "Scheduled every $IntervalHours hours until $($lastDate.ToString('yyyy-MM-dd'))."
}
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "FlyerPoster" -Action $action -Trigger $triggers -Settings $settings -Force

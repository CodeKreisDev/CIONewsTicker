<#
.SYNOPSIS
    Betreibt den CIO-Newsticker dauerhaft auf diesem Windows-Rechner.

.DESCRIPTION
    installieren      Installiert oder aktualisiert die App aus diesem Repository und startet sie.
    status            Zeigt, ob alles läuft.
    neustart          Startet beide Prozesse neu, z. B. nach einer Änderung der .env.
    stoppen           Hält beide Prozesse an, bis "neustart" oder "installieren" aufgerufen wird.
    wiederherstellen  Ersetzt die Datenbank durch die mit -Sicherung angegebene Datei.
    entfernen         Entfernt den Autostart. Daten, Sicherungen und .env bleiben erhalten.

    Die Prozesse laufen unter dem angemeldeten Benutzer, ohne Adminrechte und ohne Fenster.
    Die Aufgabenplanung startet sie bei der Anmeldung und prüft alle fünf Minuten,
    ob sie noch laufen.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File deploy\windows\dienste.ps1 installieren
#>
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateSet('installieren', 'status', 'neustart', 'stoppen', 'wiederherstellen', 'entfernen')]
    [string]$Aktion,
    [string]$Ziel = (Join-Path $env:LOCALAPPDATA 'CIONewsticker'),
    [string]$Aufgabenordner = '\CIO-Newsticker\',
    [string]$Sicherung
)

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Prozesse = 'scheduler', 'bot'
$Python = Join-Path $Ziel 'venv\Scripts\python.exe'
$Datenbank = Join-Path $Ziel 'data\cionews.db'

function Get-Aufgabe {
    Get-ScheduledTask -TaskPath $Aufgabenordner -ErrorAction SilentlyContinue |
        Where-Object { $Prozesse -contains $_.TaskName }
}

function Assert-Installiert {
    if (@(Get-Aufgabe).Count -ne $Prozesse.Count) {
        throw 'Die App ist nicht installiert. Bitte zuerst "installieren" aufrufen.'
    }
}

function Assert-Erfolg([string]$Schritt) {
    if ($LASTEXITCODE -ne 0) { throw "$Schritt ist fehlgeschlagen (Code $LASTEXITCODE)." }
}

function Copy-Datenbank([string]$Von, [string]$Nach) {
    & $Python -c 'import sys; from cio_info_agent.infrastructure.persistence.sicherung import kopiere_datenbank; kopiere_datenbank(sys.argv[1], sys.argv[2])' $Von $Nach
    Assert-Erfolg "Das Kopieren der Datenbank $Von"
}

function Get-AppProzess {
    # The launcher in the environment starts the real interpreter as a child process.
    $muster = [regex]::Escape((Join-Path $Ziel 'venv')) + '.*-m cio_info_agent (scheduler|bot)'
    $alle = @(Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'")
    $starter = @($alle | Where-Object { $_.CommandLine -match $muster })
    $starter
    $alle | Where-Object { $starter.ProcessId -contains $_.ParentProcessId }
}

function Stop-App {
    # Disabled first, so that the five-minute check does not start them again.
    Get-Aufgabe | Disable-ScheduledTask | Out-Null
    $nummern = @(Get-AppProzess | ForEach-Object { $_.ProcessId })
    Get-Aufgabe | Stop-ScheduledTask
    if ($nummern) {
        Wait-Process -Id $nummern -Timeout 20 -ErrorAction SilentlyContinue
        if (Get-Process -Id $nummern -ErrorAction SilentlyContinue) {
            throw 'Die Prozesse lassen sich nicht beenden.'
        }
    }
}

function Start-App {
    Get-Aufgabe | Enable-ScheduledTask | Out-Null
    Get-Aufgabe | Start-ScheduledTask
    # The first start after an installation takes longer, because Windows scans the new files.
    $ende = (Get-Date).AddSeconds(60)
    do {
        Start-Sleep -Seconds 2
        & $Python -c 'import sys; from cio_info_agent.infrastructure.prozess_sperre import laeuft; sys.exit(not (laeuft(sys.argv[1], "scheduler") and laeuft(sys.argv[1], "bot")))'.Replace('"', "'") $Datenbank
    } while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $ende)
}

function Show-Status {
    if (Test-Path (Join-Path $Ziel 'version.txt')) {
        Write-Host "Version: $(Get-Content (Join-Path $Ziel 'version.txt'))"
    }
    foreach ($aufgabe in Get-Aufgabe) {
        if ($aufgabe.State -eq 'Disabled') { Write-Host "Autostart $($aufgabe.TaskName): angehalten" }
    }
    Push-Location $Ziel
    try {
        $env:PYTHONUTF8 = '1'
        [Console]::OutputEncoding = [Text.Encoding]::UTF8
        & $Python -m cio_info_agent status
    }
    finally { Pop-Location }
    Write-Host "Ordner: $Ziel (Einstellungen: .env, Protokolle: logs, Sicherungen: data\sicherungen)"
}

function Install-App {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv ist nicht installiert.' }
    $zielEnv = Join-Path $Ziel '.env'
    $repoEnv = Join-Path $Repo '.env'
    if (-not (Test-Path $zielEnv) -and -not (Test-Path $repoEnv)) {
        throw "Es fehlt die Datei .env. Bitte .env.example nach $zielEnv kopieren und ausfüllen."
    }
    $quelleEnv = if (Test-Path $zielEnv) { $zielEnv } else { $repoEnv }
    if (Select-String -Path $quelleEnv -Pattern '^\s*CIO_DB_PATH\s*=\s*\S' -Quiet) {
        throw "CIO_DB_PATH wird hier nicht unterstützt. Bitte die Zeile aus $quelleEnv entfernen."
    }

    foreach ($ordner in 'data', 'logs') {
        New-Item -ItemType Directory -Force (Join-Path $Ziel $ordner) | Out-Null
    }
    # Prepared next to the running version, so that a failed download or build changes nothing.
    $venv = Join-Path $Ziel 'venv'
    $umgebung = Get-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
    try {
        Set-Item Env:UV_PROJECT_ENVIRONMENT "$venv-neu"
        uv sync --project $Repo --frozen --no-dev --no-editable --reinstall-package cio-info-agent --quiet
        Assert-Erfolg 'Die Installation der Programmdateien'
    }
    finally {
        if ($umgebung) { Set-Item Env:UV_PROJECT_ENVIRONMENT $umgebung.Value }
        else { Remove-Item Env:UV_PROJECT_ENVIRONMENT }
    }

    Stop-App
    if (Test-Path "$venv-alt") { Remove-Item -Recurse -Force "$venv-alt" }
    if (Test-Path $venv) { Rename-Item $venv "$venv-alt" }
    Rename-Item "$venv-neu" $venv
    if (Test-Path "$venv-alt") { Remove-Item -Recurse -Force "$venv-alt" -ErrorAction SilentlyContinue }

    if (-not (Test-Path $zielEnv)) {
        Copy-Item $repoEnv $zielEnv
        Write-Host 'Zugangsdaten aus dem Repository-Ordner übernommen.'
    }
    $repoDatenbank = Join-Path $Repo 'data\cionews.db'
    if (-not (Test-Path $Datenbank) -and (Test-Path $repoDatenbank)) {
        # Without the previous state, articles would be sent a second time.
        Copy-Datenbank $repoDatenbank $Datenbank
        Write-Host 'Bisherige Datenbank übernommen.'
    }
    $stand = git -C $Repo describe --always --dirty
    Set-Content -Encoding ASCII (Join-Path $Ziel 'version.txt') "$stand, installiert am $(Get-Date -Format 'dd.MM.yyyy HH:mm')"

    $benutzer = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    foreach ($prozess in $Prozesse) {
        $befehl = New-ScheduledTaskAction -Execute (Join-Path $Ziel 'venv\Scripts\pythonw.exe') `
            -Argument "-m cio_info_agent $prozess --log-dir logs" -WorkingDirectory $Ziel
        $ausloeser = @(
            New-ScheduledTaskTrigger -AtLogOn -User $benutzer
            New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
        )
        # IgnoreNew turns the repetition into a check: it only starts what is not running.
        $regeln = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
        $konto = New-ScheduledTaskPrincipal -UserId $benutzer -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskPath $Aufgabenordner -TaskName $prozess -Force `
            -Action $befehl -Trigger $ausloeser -Settings $regeln -Principal $konto `
            -Description 'CIO-Newsticker, eingerichtet mit deploy\windows\dienste.ps1' | Out-Null
    }
    Start-App
}

function Restore-Datenbank {
    if (-not $Sicherung) { throw 'Bitte die Sicherung mit -Sicherung <Datei> angeben.' }
    # ProviderPath also works for network shares.
    $quelle = (Resolve-Path $Sicherung).ProviderPath
    # Copied and checked first: a damaged backup must not cost the current database.
    $geprueft = Join-Path $Ziel 'data\wiederherstellung.db'
    Copy-Datenbank $quelle $geprueft
    Stop-App
    $alt = Join-Path $Ziel "data\vor-wiederherstellung-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    New-Item -ItemType Directory $alt | Out-Null
    # The WAL files belong to the old database and would damage the restored one.
    foreach ($endung in '', '-wal', '-shm') {
        if (Test-Path "$Datenbank$endung") { Move-Item "$Datenbank$endung" $alt }
    }
    Move-Item $geprueft $Datenbank
    Write-Host "Wiederhergestellt. Die bisherige Datenbank liegt in $alt."
    Start-App
}

try {
    switch ($Aktion) {
        'installieren' { Install-App; Show-Status }
        'status' { Assert-Installiert; Show-Status }
        'neustart' { Assert-Installiert; Stop-App; Start-App; Show-Status }
        'stoppen' { Assert-Installiert; Stop-App; Write-Host 'Angehalten. Bis zum Neustart kommt kein Briefing.' }
        'wiederherstellen' { Assert-Installiert; Restore-Datenbank; Show-Status }
        'entfernen' {
            Assert-Installiert
            Stop-App
            Get-Aufgabe | Unregister-ScheduledTask -Confirm:$false
            Write-Host "Autostart entfernt. Daten und Einstellungen liegen weiter in $Ziel."
        }
    }
}
catch {
    Write-Host "FEHLER: $($_.Exception.Message)"
    if (Get-Aufgabe | Where-Object { $_.State -eq 'Disabled' }) {
        Write-Host 'ACHTUNG: Die App ist angehalten, es kommt kein Briefing. Nach der Behebung "neustart" oder "installieren" aufrufen.'
    }
    exit 1
}

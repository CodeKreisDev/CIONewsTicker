- source_spec: `_bmad-output/implementation-artifacts/spec-1-1-projekt-grundgeruest-zugriffsschutz.md`
  summary: Audit-/Logging-Spur für akzeptierte und abgelehnte Zugriffsversuche in `is_whitelisted` ergänzen, sobald ein echter Telegram-Message-Handler existiert.
  evidence: Review-Fund BH-7 (Story 1.1): `is_whitelisted` ist bewusst eine pure Funktion ohne Seiteneffekte; Logging gehört in den aufrufenden Handler, der erst mit der echten Long-Polling-Verdrahtung entsteht (nicht Teil von Story 1.1).
  status: erledigt 2026-12-28: abgelehnte Zugriffe werden im Handler ohne Chat-ID geloggt
- source_spec: `_bmad-output/implementation-artifacts/spec-1-2-artikel-aus-rss-quellen-einlesen.md`
  summary: Operatives Logging/Monitoring für dauerhaft fehlschlagende Quellen (z. B. die unverifizierte Haufe-Immobilien-URL) ergänzen.
  evidence: Review-Fund Story 1.2: `IngestionErgebnis.fehlgeschlagene_quellen` wird aktuell an den Aufrufer zurückgegeben, aber nirgends geloggt/gemeldet. Deckt sich mit PRD §8 Open Question 7 und dem bereits in der Architecture Spine geführten "Monitoring/Alerting"-Deferred-Item — keine neue Entscheidung, nur ein weiterer Beleg für den Bedarf.
  status: teilweise erledigt 2026-12-28: Ausfälle werden geloggt und im Briefing genannt; aktives Alerting offen
- source_spec: `_bmad-output/implementation-artifacts/spec-1-2-artikel-aus-rss-quellen-einlesen.md`
  summary: Feed-URLs konfigurierbar machen (z. B. Umgebungsvariablen-Override), damit ein Fix für die unverifizierte Haufe-Immobilien-URL keinen Code-Redeploy braucht.
  evidence: Review-Fund Story 1.2 (Blind Hunter): aktuell sind alle fünf Feed-URLs in `quellen_konfiguration.py` hartcodiert. Nicht Teil des ursprünglichen Scopes, aber eine sinnvolle Betriebsverbesserung.
  status: offen; Haufe-URL ist seit 2026-11-29 korrigiert
- source_spec: `_bmad-output/implementation-artifacts/spec-1-2-artikel-aus-rss-quellen-einlesen.md`
  summary: Datenbank-Index auf `artikel.status` und `artikel.quelle` ergänzen, sobald Story 1.3 (Scoring) tatsächlich nach Status filtert.
  evidence: Review-Fund Story 1.2 (Blind Hunter): noch kein Code fragt nach Status/Quelle; ein Index jetzt wäre spekulativ (Rule of Three, siehe Architecture Spine Prinzipien).
  status: erledigt: Index auf artikel.status; nach Quelle wird nicht gefiltert
- source_spec: `_bmad-output/implementation-artifacts/spec-1-3-artikel-nach-relevanz-bewerten-und-filtern.md`
  summary: Schema-Migrationsstrategie (z. B. ALTER TABLE statt nur CREATE TABLE IF NOT EXISTS) einführen, bevor das System erstmals echt produktiv betrieben wird.
  evidence: Review-Fund Story 1.3 (Blind Hunter): neue Spalten (`beschreibung`, `relevanz_score`) würden eine bereits bestehende, abweichend strukturierte Datenbank nicht migrieren. Aktuell ohne Schaden, da noch keine echte Produktivbereitstellung existiert.
  status: offen: nötig, sobald sich das Schema nach dem ersten Produktivstart ändert
- source_spec: `_bmad-output/implementation-artifacts/spec-1-3-artikel-nach-relevanz-bewerten-und-filtern.md`
  summary: Retry-Limit bzw. Dead-Letter-Mechanismus für Artikel einführen, deren Scoring dauerhaft fehlschlägt (bleiben sonst für immer im Zustand EINGEGANGEN und werden bei jedem Lauf erneut kostenpflichtig angefragt).
  evidence: Review-Fund Story 1.3 (Blind Hunter): kein Retry-Limit vorhanden. Eigenständiges Scope (Retry-/Circuit-Breaker-Policy-Design), über diese Story hinausgehend.
  status: teilweise erledigt 2026-12-28: Abbruch nach 5 Ausfällen in Folge; Limit pro Artikel offen
- source_spec: `_bmad-output/implementation-artifacts/spec-1-3-artikel-nach-relevanz-bewerten-und-filtern.md`
  summary: Optimistic-Concurrency-Control für `ArtikelRepository.aktualisiere` ergänzen (z. B. WHERE-status-Guard + Konfliktbehandlung), sobald ein zweiter Prozess (künftiger Telegram-Listener) tatsächlich gleichzeitig Artikel-Zustände schreibt.
  evidence: Review-Fund Story 1.3 (Edge Case Hunter): aktuell existiert noch kein zweiter schreibender Prozess (Listener noch nicht verdrahtet); volle Optimistic-Concurrency-Control wäre aktuell spekulativer Mehraufwand ohne realen Bedarf (Rule of Three). Die einfachere Existenzprüfung (Fail-Fast bei nicht existierender ID) wurde bereits ergänzt.

## Deferred from: code review Epic 1 und 2 (2026-12-28)

- Nicht zugestelltes Briefing: erledigt 2026-12-28, seine Artikel und Warnungen sind im nächsten Briefing wieder Kandidaten; nur mit Link genannte Artikel ohne Zusammenfassung nicht.
- Artikelabruf: nur die erste aufgelöste IP wird versucht, `charset` aus Meta-Tags wird ignoriert, Teaser-`<article>` können den Haupttext verdrängen.
- Architektur: Zustellablauf und Versandstatus liegen in `infrastructure/runtime.py` statt hinter einem TelegramPort bzw. im Domänenmodell; eigenes Refactoring.
- Dauerbetrieb: erledigt 2026-12-28 für ein Windows-Notebook (`deploy/windows/dienste.ps1`: Autostart, Neustart nach Absturz, tägliche Sicherung, Alarm über Healthchecks.io). Offen: Betrieb ohne angemeldeten Benutzer bzw. auf einem Server.
- Repo-Scan: erledigt 2026-12-29, hohe BSI-Meldungen werden vor der Auswahl abgeglichen und bei einem Treffer immer gemeldet. Offen: Nicht ausgewählte Nachrichten anderer Quellen und BSI-Meldungen ohne Stufe werden weiterhin nicht abgeglichen; „mittel“ und „niedrig“ bleiben per Regel außen vor.
- Repo-Scan: Betriebssystem und Pakete innerhalb von Docker-Images werden nicht ausgewertet; Meldungen zu Linux-Distributionen ergeben daher meist „kein Treffer“.
- Python-Version: Die Spine nennt 3.15, `pyproject.toml` erlaubt ab 3.12.
- Komfort: Tippanzeige während des Deep Dives, Bezug auf das Datum der Nachricht, Links ohne Tracking-Parameter erkennen.
- BSI: Wird eine bekannte Warnung später auf „kritisch“ oder „hoch“ hochgestuft, wird sie unter demselben Link nicht neu bewertet und nicht mit dem Repository abgeglichen.
- Repo-Scan: Liefert das LLM zu einer einzelnen hohen Warnung dauerhaft keine auswertbare Antwort, bleibt sie offen und wird jeden Tag im Briefing gezählt; ein Limit pro Artikel fehlt wie beim Scoring.
- Scoring: Betrifft ein LLM-Ausfall um 04:00 nur die letzten 1 bis 4 Artikel, wird das Briefing trotzdem gespeichert, mit Hinweis auf die unbewerteten Artikel.

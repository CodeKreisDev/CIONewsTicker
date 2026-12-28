---
title: 'Code-Review Epic 1 und 2 (Stories 1.4, 1.5, 2.1, 2.2)'
type: 'review'
created: '2026-12-28'
status: 'done'
baseline_commit: 'a7ae093'
---

# Code-Review Epic 1 und 2

Geprüft wurde Commit `a7ae093` gegen `main`: vier BMAD-Prüfebenen, eine Prüfung gegen
die echten Feeds und Artikelseiten, danach Gegenprüfung jedes Befunds. Nach den
Korrekturen folgten ein zweites Review und eine Ende-zu-Ende-Simulation mit echten
Feed-Daten sowie simuliertem Telegram und LLM.

**Ergebnis:** 26 Befunde behoben, 7 Entscheidungen getroffen, 5 Punkte zurückgestellt.
Das zweite Review ergab 6 weitere Befunde (ohne Doppelnennungen: ein schwerer, zwei
mittlere, drei kleine), ebenfalls behoben.

**Nachtrag:** Der erste echte Lauf mit Telegram und LLM am 2026-12-28 war erfolgreich. Danach
wurden gekennzeichnete Werbung, die BSI-Altersgrenze und die Deep-Dive-Formatierung angepasst.

## Entscheidungen

Sofern nicht anders vermerkt, vom Agenten im Rahmen der beauftragten autarken Umsetzung
getroffen; vom Product Owner änderbar.

- [x] [Review][Decision] Ein gemeldeter Link wird nie erneut gesendet.
- [x] [Review][Decision] Deep Dive zu BSI und Golem: ehrliche Meldung mit Link.
- [x] [Review][Decision] Feeds zusätzlich alle zwei Stunden ohne LLM-Aufruf einlesen.
- [x] [Review][Decision] Ungewisser Versand wird nicht automatisch wiederholt; Anleitung im README.
- [x] [Review][Decision] Neue Einträge, die älter als drei Tage sind, werden übersprungen (nach dem ersten echten Lauf vom Product Owner angepasst: BSI sieben Tage).
- [x] [Review][Decision] Das Briefing nennt die Zahl nicht aufgenommener relevanter Artikel.
- [x] [Review][Decision] Heise und Golem bleiben als Quellen 6 und 7 (vom Product Owner am 2026-12-28 bestätigt).

## Behobene Befunde

**Schwer**
- [x] [Review][Patch] Eine unbrauchbare LLM-Antwort verhinderte das ganze Briefing.
- [x] [Review][Patch] Eindeutige Telegram-Fehler wurden nie erneut versucht.
- [x] [Review][Patch] Jobs entfielen, wenn der Scheduler mehr als eine Sekunde zu spät war.
- [x] [Review][Patch] Die Zustellung überholte eine laufende Vorbereitung.
- [x] [Review][Patch] Ein kurzer Ausfall aller Feeds um 04:00 kostete den ganzen Tag.
- [x] [Review][Patch] Deep Dive fasste Cookie-Seiten und leere Seitenhüllen zusammen.
- [x] [Review][Patch] Zweites Review: Ein LLM-Ausfall während des Nachtlaufs führte zu einem falschen „nichts Relevantes“.

**Mittel**
- [x] [Review][Patch] Pipeline: Fehlalarm bei einem nicht bewertbaren Artikel, fehlender Abbruch bei LLM-Ausfall, ältere Artikel bei Gleichstand bevorzugt.
- [x] [Review][Patch] Deep Dive: falsche Auskunft nach ungewissem Versand, fehlender Hinweis auf Briefing-Artikel, zu kleines Seitenlimit.
- [x] [Review][Patch] LLM: zu knappes Ausgabelimit, abgekündigtes OpenAI-Standardmodell, abgeschnittene OpenAI-Antworten.
- [x] [Review][Patch] Fehlerursachen fehlten im Log; Testlücken bei Versand, Zeitplan, Escaping und TLS.
- [x] [Review][Patch] Zweites Review: Link eines Artikels ohne Zusammenfassung wurde erneut gesendet; ein Test schützte die Deduplizierung nicht.

**Klein**
- [x] [Review][Patch] Befehlsvarianten, Fehlertexte, HTML-Auswertung, Score-Erkennung, leere Einstellungen, IPv6-Sonderformen, Bot-Start ohne Netz, Einzahlformen, README.

## Zurückgestellt

Siehe `deferred-work.md`, Abschnitt „Code Review Epic 1 und 2 (2026-12-28)“.

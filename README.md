# SmartRechnung — Doppelklick, loslegen

Kleine, kostenlose Desktop-App für Freiberufler und kleine Unternehmen: Du
schreibst eine ganz normale Rechnung, die App erzeugt automatisch ein
**ZUGFeRD-E-Rechnung-PDF** nach EN 16931, wie es das deutsche Gesetz für
E-Rechnungen verlangt.
Alles läuft lokal auf deinem Rechner — es gibt keinen Server, keine Cloud,
niemand sieht deine Daten.

> **Für wen?** Freiberufler, Handwerker, kleine GmbHs — alle, die
> E-Rechnungen stellen müssen und keine teure Buchhaltungssoftware kaufen wollen.

**Ab wann ist die E-Rechnung Pflicht?** Die Regeln gelten für Rechnungen
zwischen Unternehmen in Deutschland (Stand Dezember 2026, keine Steuerberatung):

- **Empfangen** müssen alle Unternehmen E-Rechnungen seit Januar 2025 können.
- **Ausstellen** müssen sie Unternehmen mit mehr als 800.000 € Vorjahresumsatz
  ab Januar 2027, alle übrigen ab Januar 2028.
- **Kleinunternehmer** (§ 19 UStG) sind vom Ausstellen ausgenommen, vom
  Empfangen nicht.

## So einfach ist es

1. **Datei runterladen** für dein System
   (Windows: `SmartRechnung-Windows.zip`, Mac: `SmartRechnung-macOS.zip`,
   Linux: `SmartRechnung-Linux.tar.gz`). Die Mac-App braucht einen Mac mit
   Apple-Prozessor (M1 oder neuer).
2. **Entpacken** und `SmartRechnung` doppelklicken. Es öffnet sich ein Fenster.
3. **Firmendaten eintragen** (einmalig). Das sieht aus wie ein normales Formular.
4. **Rechnung schreiben** — Empfänger, Positionen, Preise rein.
5. Button „Rechnung erzeugen" → fertig. Du bekommst ein PDF, das gleichzeitig
   eine E-Rechnung ist.

Das war's. Kein Terminal, keine Installation von irgendwas anderem, keine
Konfigurationsdateien.

**Beim ersten Start auf dem Mac** meldet macOS, dass es die App nicht prüfen
kann, weil sie nicht von Apple beglaubigt ist. So erlaubst du sie einmalig:

1. Schließe die Meldung, ohne die App in den Papierkorb zu legen.
2. Öffne „Systemeinstellungen“ > „Datenschutz & Sicherheit“.
3. Klicke weiter unten bei SmartRechnung auf „Dennoch öffnen“.

## Was die App noch kann

- **Eingangsrechnungen**: E-Rechnungen hochladen, prüfen, lesbar anzeigen und archivieren
- **Prüfung** nach den offiziellen EN-16931-Regeln, dazu ein Vergleich von PDF und XML
- **Kunden** sowie **Artikel und Leistungen** speichern und wiederverwenden
- **E-Mail-Versand** direkt aus der App, über dein eigenes Mail-Konto
- **Mehrere Firmen** mit eigenen Daten, Nummern und Vorlagen

## Zwei Wege zum PDF — Umschalter im Formular

- **Modus „In der App erzeugen"** *(Empfehlung)*: Du tippst die Daten ein,
  die App baut ein hübsches PDF **und** hängt das XML dran. Ein Schritt.
- **Modus „Eigenes PDF hochladen"**: Du hast deine eigene schöne Vorlage
  (aus Word, InDesign, egal was) und willst nur das E-Rechnungs-XML
  reingehängt haben. Dann tippst du daneben die gleichen Zahlen wie im PDF
  und lädst dein PDF hoch. Die App bettet das XML ein.

## Eigene Rechnungsvorlage — dein Design

Zu jeder Firma legt die App zwei fertige Vorlagen an. Sie liegen im Datenordner
unter `companies/<Firma>/templates/`:
- `standard.html` — klassische Geschäftsrechnung mit farbigem Kopf
- `minimal.html` — reduziertes Layout

Du kannst eigene daneben legen — das ist normales HTML/CSS, lässt sich mit
jedem Texteditor bearbeiten. Bilder müssen im Ordner `branding/` der Firma
liegen: Beim Erzeugen des PDFs lädt die App nichts aus dem Internet.

In den Einstellungen wählst du dann aus, welche Vorlage für deine Rechnungen
genutzt wird. Logo, Farben und Fußzeilen stellst du auch dort ein — ohne eine
Datei anfassen zu müssen. „Design aus PDF“ übernimmt Logo, Farben und Schrift
aus einer Rechnung, die du schon hast.

## Wo liegen deine Daten?

Alles liegt lokal auf deinem Rechner in einem Ordner namens `SmartRechnung`:

- **Windows:** `C:\Users\<DeinName>\Documents\SmartRechnung`
- **macOS:** `~/Documents/SmartRechnung`
- **Linux:** `~/.local/share/SmartRechnung`

Unter „Einstellungen“ > „Datenordner“ kannst du alles an einen anderen Ort
umziehen. Cloud-Ordner und Netzlaufwerke sind dafür nicht geeignet.

Darin findest du:
- `erechnung.db` — die kleine Datenbank
- `companies/<Firma>/` — je Firma ein Ordner mit:
  - `invoices/<Jahr>/<Nummer>.pdf` — deine erzeugten E-Rechnungen
  - `invoices/<Jahr>/<Nummer>.xml` — das XML zusätzlich einzeln (Backup)
  - `eingang/` — empfangene Rechnungen
  - `templates/` — Rechnungsvorlagen zum Anpassen
  - `branding/` — dein Logo
  - `seller.json`, `branding.json` — deine Einstellungen
- `geloeschte-firmen/` — Rechnungen von Firmen, die du in der App gelöscht hast

Das SMTP-Passwort steht unverschlüsselt in `seller.json`. Nimm am besten ein
eigenes App-Passwort deines Mail-Anbieters.

**Dieser Ordner ist dein Backup-Ziel.** Sichere ihn regelmäßig auf einen
USB-Stick oder als Kopie in die Cloud deiner Wahl (8 Jahre Aufbewahrungspflicht
für Rechnungen).

### Speicherort: Kopien zum Weitergeben

Der Datenordner ist das Archiv der App. Mit „Speichern“ legst du zusätzlich eine
Kopie von PDF oder XML im **Speicherort** ab. Den stellst du für jede Firma
einzeln ein, sonst ist es `Downloads/SmartRechnung`. Er darf auch in der Cloud
liegen.

Im Speicherort sind Platzhalter erlaubt, z. B. `~/Documents/Rechnungen/{year}`
oder `~/Documents/Rechnungen/{year}/{mm:02d}`. Es zählt das Rechnungsdatum.

## GoBD-konform

Die App erfüllt die wichtigsten Punkte der deutschen GoBD-Vorschriften:

- **Unveränderbar**: Jede Rechnung ist mit SHA-256-Hash gesichert. Hashes
  werden verkettet. Wird nachträglich eine alte Rechnung manipuliert, bricht
  die Kette — die App zeigt dir das sofort als Warnung an.
- **Vollständig**: Jede Rechnung landet als PDF + XML im Ordner.
- **Nachvollziehbar**: Audit-Log mit Zeitstempel in der Datenbank.
- **Prüfer-tauglich**: Unter „GoBD-Export" bekommst du ein fertiges ZIP
  mit allen Ausgangs- und Eingangsrechnungen, Hash- und Änderungsprotokoll
  und Verfahrensdokumentation. Es landet im Speicherort der Firma.

## Für Entwickler — selbst bauen

Du brauchst Python 3.12. So startest du die App zum Entwickeln:

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Chromium für die PDF-Erzeugung
python -m playwright install chromium

python launcher.py
```

Die fertigen Pakete baut GitHub. Der Aufruf `pyinstaller erechnung.spec --clean`
allein reicht dafür nicht: Der Workflow packt zusätzlich Chromium ein und erzeugt
auf dem Mac das Icon.

Der Workflow in `.github/workflows/build.yml` baut bei einem Git-Tag `v*`
automatisch die Pakete für Windows, macOS und Linux und hängt sie an das
GitHub-Release.

Für den Mac hat GitHub nicht immer einen Rechner frei. Dann startet
`mac-neu-versuchen.yml` den Job bis zu fünfmal neu. Hilft auch das nicht, baust
du die Mac-App selbst und lädst `SmartRechnung-macOS.zip` von Hand am Release hoch.

## Freunden geben

1. Du setzt einen neuen Tag und pushst ihn: `git tag v1.2.3 && git push origin v1.2.3`.
   Der Name muss mit `v` beginnen, sonst baut GitHub nicht.
2. GitHub baut die drei Pakete.
3. Du schickst deinem Onkel den Link zu `SmartRechnung-Windows.zip`.
4. Er entpackt, doppelklickt, trägt seine Firmendaten ein, schreibt Rechnungen.

**Deine Rechnungen bleiben bei dir. Seine bleiben bei ihm.** Die Apps reden
nie miteinander, kein Server dazwischen.

## Lizenz & Basis

Open Source, permissive Lizenzen. Verwendete Bibliotheken:
- [FastAPI](https://fastapi.tiangolo.com/), [SQLAlchemy](https://sqlalchemy.org/), [Jinja2](https://palletsprojects.com/p/jinja/)
- [Playwright](https://playwright.dev/python/) mit Chromium für PDF-Erzeugung
- [factur-x](https://pypi.org/project/factur-x/) für ZUGFeRD-Einbettung
- [pywebview](https://pywebview.flowrl.com/) für das Desktop-Fenster
- [PyInstaller](https://pyinstaller.org/) für das Packaging

Keine Abo-Kosten, keine Cloud, keine Datenweitergabe.

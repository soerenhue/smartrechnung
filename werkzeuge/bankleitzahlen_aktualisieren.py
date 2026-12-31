"""Erzeugt app/bankleitzahlen.csv aus der Bankleitzahlendatei der Bundesbank.

Die Bundesbank veröffentlicht vierteljährlich eine neue Datei:
https://www.bundesbank.de/de/aufgaben/unbarer-zahlungsverkehr/serviceangebot/bankleitzahlen/download-bankleitzahlen-602592

1. Dort "Bankleitzahlendateien ungepackt", Format CSV, herunterladen.
2. python werkzeuge/bankleitzahlen_aktualisieren.py <Datei> <gültig ab, z. B. 07.12.2026>
"""

import csv
import sys
from pathlib import Path

ZIEL = Path(__file__).resolve().parent.parent / "app" / "bankleitzahlen.csv"


def main(quelle: str, gueltig_ab: str) -> None:
    with open(quelle, encoding="cp1252", newline="") as f:
        # Merkmal 1: der Eintrag, der die Bankleitzahl führt. Alle anderen sind Filialen.
        zeilen = [z for z in csv.DictReader(f, delimiter=";") if z["Merkmal"] == "1"]
    if len(zeilen) < 1000:
        raise SystemExit("Die Datei enthält zu wenige Banken, nichts geändert.")
    with open(ZIEL, "w", encoding="utf-8", newline="") as f:
        f.write(f"# Quelle: Deutsche Bundesbank, Bankleitzahlendatei, gültig ab {gueltig_ab}\n")
        aus = csv.writer(f, delimiter=";", lineterminator="\n")
        for z in sorted(zeilen, key=lambda z: z["Bankleitzahl"]):
            aus.writerow([z["Bankleitzahl"], z["BIC"].strip(), z["Bezeichnung"].strip()])
    print(f"{len(zeilen)} Banken nach {ZIEL} geschrieben")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])

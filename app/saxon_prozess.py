"""Wendet die offiziellen EN-16931-Regeln (XSLT 2.0) in einem eigenen Prozess an.

Saxon stürzt ab, wenn es außerhalb des Haupt-Threads läuft. Der Server der App
läuft aber nie dort. Im eigenen Prozess kann ein Absturz die App nicht beenden.
Die Daten gehen über Dateien, weil die gepackte App unter Windows keine
Standardein- und -ausgabe hat.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCHALTER = "--en16931-regeln"


def transformiere(xml: str, xslt_file: Path, timeout: float = 60) -> bytes:
    """Startet den Prozess und liefert das Ergebnis der Transformation."""
    if getattr(sys, "frozen", False):
        befehl = [sys.executable, SCHALTER]
    else:
        befehl = [sys.executable, str(Path(__file__).resolve()), SCHALTER]
    with tempfile.TemporaryDirectory(prefix="smartrechnung-") as ordner:
        ein, aus, fehler = (Path(ordner) / n for n in ("ein.xml", "aus.xml", "fehler.txt"))
        ein.write_text(xml, encoding="utf-8")
        p = subprocess.run([*befehl, str(xslt_file), str(ein), str(aus), str(fehler)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode != 0 or not aus.exists():
            grund = fehler.read_text(encoding="utf-8") if fehler.exists() else "ohne Meldung"
            raise RuntimeError(f"Prüfprozess beendet mit {p.returncode}: {grund}")
        return aus.read_bytes()


def main(argv: list[str]) -> int:
    xslt, ein, aus, fehler = argv
    try:
        from saxonche import PySaxonProcessor

        saxon = PySaxonProcessor(license=False)
        regeln = saxon.new_xslt30_processor().compile_stylesheet(stylesheet_file=xslt)
        dokument = saxon.parse_xml(xml_text=Path(ein).read_text(encoding="utf-8"))
        ergebnis = regeln.transform_to_string(xdm_node=dokument)
        if not ergebnis:
            raise RuntimeError("Saxon lieferte kein Ergebnis")
        Path(aus).write_text(ergebnis, encoding="utf-8")
        return 0
    except Exception as e:
        Path(fehler).write_text(f"{type(e).__name__}: {e}", encoding="utf-8")
        return 1


if __name__ == "__main__" and sys.argv[1:2] == [SCHALTER]:
    # Ohne Aufräumen von Saxon beenden, das Ergebnis ist geschrieben
    os._exit(main(sys.argv[2:]))

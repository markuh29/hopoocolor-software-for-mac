# Hopoocolor Software for Mac — HPCS-320 Studio

Native macOS software (Python + PySide6) for the **Hopoocolor HPCS-320** handheld spectrometer, replacing the Windows-only OHSP 1.50 software. The serial protocol was reconstructed for interoperability; see [PROTOCOL.md](PROTOCOL.md). UI and documentation are in German.

> **Unofficial project.** Not affiliated with, endorsed by or supported by Hopoocolor. All trademarks belong to their owners. Use at your own risk; the software deliberately never sends the device's calibration/parameter write commands.

---


Mac-Software für das Spektrometer **HPCS-320**. Sie ersetzt die Windows-Software OHSP 1.50. Das Kommunikationsprotokoll wurde aus `OHSP.exe` rekonstruiert (Details in [PROTOCOL.md](PROTOCOL.md)).

> **Status:** Gegen den eingebauten Simulator getestet und am 17.11.2026 mit einem echten HPCS-320B verifiziert (Details in PROTOCOL.md).

## Starten

Doppelklick auf **`HPCS-320 Studio.command`**.
Beim ersten Start wird die Python-Umgebung unter `~/.venvs/hpcs320` eingerichtet (1–2 Minuten). Sie liegt bewusst außerhalb des Synology-Ordners, damit nicht Hunderte MB mitsynchronisiert werden.

Falls macOS den Start blockiert: Rechtsklick → *Öffnen*.

## Bedienung

1. HPCS-320 per USB anschließen und einschalten. Ein Treiber ist nicht nötig, der Port erscheint als `/dev/cu.usbmodem…`.
2. Oben den Anschluss wählen → **Verbinden**. Ohne Gerät **„Simulator“** wählen.
3. Links im Panel **Aufnahme** mit **Neues Licht …** (⌘N) das Licht anlegen. Alle folgenden Messungen bekommen diesen Lichtnamen und die eingetragene **Testserie**.
4. Optional den **Messplan** setzen: Soll-CCT, Helligkeit, Kanal/Hue, Reflektor. Diese Angaben landen im Dateinamen und helfen dem LED-Evaluator bei der automatischen Zuordnung.
5. In der großen **Steuerleiste** über den Diagrammen den **Messmodus** wählen (*Einzeln*, *Konstant*, *Auto-Stabil*) und den grünen Knopf drücken (⌘M). Der Knopf wird während der Messung zum roten **■ Stopp**.
6. **Gerätewert lesen** holt eine Messung ab, die am Gerät selbst ausgelöst wurde.

Die Integrationszeit steht standardmäßig auf *Automatisch*. Mit *Fest* gilt der eingetragene Wert in ms.

### Einzeln

**▶ Messen** macht eine Messung und speichert sie. Bei *Messungen je Wert > 1* werden entsprechend viele Messungen zu einem Mittelwert zusammengefasst.

### Konstant

**▶ Start** misst ohne Unterbrechung. In jedem Durchgang werden *Messungen je Wert* Einzelmessungen gemittelt; Mittelwert, Streuung (σ, min/max) und Ergebnis werden gespeichert. Danach folgt die eingestellte *Pause*. Mit *Stopp nach* endet die Messung nach einer festen Zahl von Durchgängen, sonst läuft sie endlos.

- **jeden Mittelwert speichern:** Alle Durchgänge landen in der Historie und im Tab *Zeitverlauf*. Damit lassen sich z. B. Aufwärmdrift und Stabilität prüfen.
- **★ Speichern** (⌘S): Speichert den aktuellen Mittelwert als **markierte** Messung mit den gerade eingestellten Messplan-Angaben. Die Konstantmessung läuft dabei weiter. So kannst du den Messplan am Licht durchgehen (CCT/Helligkeit umstellen → kurz warten → ★), ohne neu zu starten.

### Auto-Stabil

Zum Durchmessen eines Messplans direkt am Licht, ohne am Rechner zu klicken. „Stabil“ heißt hier: **die Mittelwerte verändern sich nicht mehr**. Eine bestimmte Anzahl Messungen allein reicht nicht.

1. **▶ Start**: Es wird fortlaufend gemessen. Aus jeweils *Messungen je Mittelwert* Einzelmessungen (Standard 3) entsteht ein Mittelwert.
2. Jeder neue Mittelwert wird mit den vorherigen verglichen. Stabil ist das Licht erst, wenn die letzten *Vergleich über* Mittelwerte (Standard 3) übereinstimmen. Größter minus kleinster Mittelwert darf dabei höchstens *Max. Unterschied* betragen: Lux 1,5 %, CCT 25 K, Duv 0,0010.
3. Driftet das Licht noch (Aufwärmen, Dimm-Rampe), wandern die Mittelwerte auseinander. Die Leiste meldet dann *↺ Neuer Mittelwert weicht ab*, und der Vergleich beginnt mit den neuesten Mittelwerten von vorn.
4. Sobald die Mittelwerte übereinstimmen, wird der **Gesamtmittelwert** aller Messungen daraus gespeichert (z. B. 3 × 3 = 9). Das Programm piept, die Leiste leuchtet grün auf, und die Messung **pausiert**.
5. Licht verstellen → **⏵ Fortfahren** (⌘↩).
   - Ist *Erst Änderung abwarten* aktiv, beginnt der Vergleich erst, wenn 2 Mittelwerte in Folge vom zuletzt gespeicherten Wert abweichen. So wird dieselbe Einstellung nicht doppelt gespeichert.
   - Mit **⏵ Ohne Änderung** startet der Vergleich trotzdem sofort.
6. **★ Speichern** speichert sofort den Mittelwert aller bisher gesammelten Messungen, auch ohne Stabilität.

Die Leiste zeigt die verglichenen Mittelwerte (z. B. *1246 lx / 4652 K → 1252 lx / 4649 K*) und ihren Unterschied gegen das Limit: grün = innerhalb, orange = außerhalb. Die Diagramme zeigen die Live-Messung, markiert als *live, nicht gespeichert*.

### Export für den LED-Evaluator

**→ LED-Evaluator** (⌘E) schreibt pro Messung eine CSV im senkrechten HPCS-Geräteformat, das der Evaluator bereits liest. Spektrum 380–780 nm in mW/m²/nm, alle Gerätekennwerte, R1–R15.
- Pro Licht wird ein Unterordner angelegt; der Grundordner lässt sich im Panel wählen.
- Dateiname: `3200K_50pct_OHS-hhmmss.csv`. Der Evaluator liest daraus Aufnahmezeit, CCT, Helligkeit sowie Kanal/Hue/Reflektor.
- **Auto-Export** schreibt die Dateien schon beim Speichern: *nur manuell gespeicherte* (Einzelmessungen, ★ und Auto-Stabil) oder *alle*.
- Im Evaluator den Ordnerinhalt in **CSV-Messungen importieren** ziehen.

**HPCS-CSV importieren** liest umgekehrt Exporte des Geräts bzw. der Windows-Software (z. B. `OHS-150411.csv`) zum Ansehen und Vergleichen ein.

## Funktionen

| Bereich | Inhalt |
|---|---|
| Kacheln + Tabelle | Lux, CCT, Duv, CRI Ra, R9, TLCI, TM-30 Rf/Rg, SSI, SDCM, x/y, u′v′, Peak, dominante Wellenlänge, Halbwertsbreite, S/P, PPFD, R1–R15, Streuung der Mittelung |
| Spektrum | Farbig nach Wellenlänge, absolut (mW/m²/nm) oder normiert, Cursor-Anzeige, Anteile UV/Blau/Grün/Rot/IR, Referenzlichtart einblendbar |
| SSI | Academy-SSI gegen die Referenz bei eigener CCT (wie im Evaluator); 10-nm-Bänder Messung/Referenz und gewichtete Abweichung |
| CIE 1931 | Farbort im Normfarbdiagramm mit Planck-Kurve |
| Farbort-Detail | Vergrößerter Farbort mit Planck-Kurve, Duv-Linien (±0,003/±0,006), CCT-Isothermen, ANSI-C78.377-Feldern und MacAdam-Ellipsen (1/3/5 SDCM) |
| CRI | Balken R1–R15 (Gerät) in den Farben der Testfarben, ▲ = aus dem Spektrum berechnet |
| TM-30 | Farbvektorgrafik mit Pfeilen, Rf, Rcs und Rhs je Farbton-Segment |
| Farbproben | 16 Segment-Farben und alle 99 TM-30-Farbproben, jeweils Referenz neben Messung, mit Rf je Probe |
| TLCI | TLCI-2012 (EBU Tech 3355) mit ΔE je ColorChecker-Feld und EBU-Einstufung |
| Zeitverlauf | Lux, CCT, Duv, Ra, R9, Rf, TLCI, SSI, x, y über die Zeit je Licht/Serie, mit Fehlerbalken (σ der Mittelung), Mittelwert, Streuung und Drift |
| Vergleich | Tabelle aktuelle Messung gegen alle angehakten, inklusive SSI, TLMF und Δu′v′ zwischen den Leuchten (Licht-Matching) |
| Belichtung & Filter | Blende für ISO + Verschlusszeit bzw. fps + Umlaufblende. Farbkorrektur: Mired-Verschiebung → LEE-CTO/CTB-Filter; Duv → **CC-Wert und Plus/Minus-Green-Filter** (LEE 278/279, 246/249, 245/248, 244/247, auch Kombinationen); Abweichung zur Soll-CCT; fertiges **Filterpaket**; Bewertungen wie im LED Evaluator; Einschätzung der Farbwiedergabe |
| Messungen | Gespeichert in SQLite; Filter nach Licht, Serie und ★; bearbeiten (Name, Licht, Serie, Messplan, Notiz); per Haken überlagern/vergleichen |
| Export | LED-Evaluator (HPCS-CSV), CSV-Tabelle (Excel, `;`), JSON, ausführlicher PDF-Bericht; Import von HPCS-CSV und JSON |

**PDF-Bericht:** im Stil der LED-Evaluator-Berichte (A4 quer). Pro Messung 9 Seiten:

1. Übersicht mit Kennwert-Karten, Spektrum, Spektralanteilen, Messdaten, Bewertung nach Evaluator-Maßstab und Filter-Empfehlung
2. Farbort: CIE 1931, Detail mit ANSI-Feldern, MacAdam-Ellipsen und Duv-Linien, Farbkorrektur auf 3200/4300/5600/6500 K
3. CRI R1–R15, Gerät und eigene Berechnung
4. TM-30: Vektorgrafik sowie Rcs, Rhs und Rf je Bin
5. TM-30-Farbmuster CES 1–99
6. Farbtreue je Probe, Spektrum gegen TM-30-Referenz, Academy SSI
7. Kamera & Film: TLCI je ColorChecker-Feld, SSI gegen 3200 K und D55, Blendentabelle
8. Statistik der Mittelung (nur bei gemittelten Messungen)
9. Spektraltabelle 380–780 nm in 1-nm-Schritten

Sind mehrere Messungen ausgewählt, entsteht ein Reihenbericht mit Tabelle, Spektren, Farborten und Verlauf. Auf Wunsch hängt er für jede Messung die Detailseiten an.
| Diagnose | *Darstellung → Kommunikationsprotokoll* (Hex-Log), *Gerät → Rohdatensatz speichern* |

**Duv → CC (Grün/Magenta):** gleiche Näherung wie im LED Evaluator: `CC = |Duv| ÷ (0,004 ÷ 3,5)`, also |Duv| 0,004 ≈ CC035 ≈ 1/8 Plus/Minus Green. Positives Duv (Grünstich) → Minus Green, negatives Duv (Magentastich) → Plus Green. Der CC-Wert steht auch in der Wertetabelle und im PDF-Bericht.

**Doppelte Kontrolle:** Lux, CCT, Duv und Ra kommen vom Gerät. Zusätzlich berechnet die Software diese Werte unabhängig aus dem Spektrum (Tooltip auf den Kacheln, Tabellenende). TM-30, SSI, TLCI, PPFD und Belichtungswerte werden nur aus dem Spektrum berechnet.

**Gleiche Zahlen wie im LED-Evaluator:** TM-30, SSI und TLCI rechnen exakt wie im Evaluator; TLCI ist dessen Code. An 12 echten HPCS-Messungen aus der Evaluator-Datenbank stimmten alle Werte überein. Dass das Spektrum in mW/m²/nm vorliegt, ist an 300 echten Messungen bestätigt: Der aus dem Spektrum berechnete Lux-Wert weicht im Median nur um 0,03 % von der Geräteangabe ab.

## Erster Test mit dem Gerät

Am wichtigsten ist der folgende Befehl im Terminal, im Ordner `hpcs320-mac`:

```bash
~/.venvs/hpcs320/bin/python -m hpcs probe -v
```

Er identifiziert das Gerät, liest die Einstellungen, löst eine Messung aus und speichert alles (Hex-Log und Rohdatensätze) in `diagnose/`. Falls etwas nicht stimmt, wird es anhand dieser Dateien korrigiert. Am Ende vergleicht er die Lux-Angabe des Geräts mit dem Lux-Wert, der aus dem Spektrum berechnet wird. Stimmen beide überein, sind Einheit und Wellenlängenachse richtig.

Nicht gesicherte Annahmen (siehe PROTOCOL.md):
- welche der beiden Protokollvarianten die Firmware nutzt (die Software probiert beide automatisch),
- die Bedeutung der Werte beim Startbefehl (1 = automatische, 2 = feste Integrationszeit),
- ob das Gerät sich als `HPCS-320` meldet. Die Exporte im Evaluator nennen `HPCS-320B`; meldet es sich anders, warnt die Software, und der Datensatz-Aufbau muss mit dem Probe-Ergebnis geprüft werden.

**Absichtlich nicht eingebaut:** die Schreibbefehle für Kalibrierung und Geräteparameter (0x0D, 0x27). Ein Fehler dabei könnte die Kalibrierung im Gerät zerstören.

## Notlösung: Original-Software unter Wine

Homebrew hat Wine am 01.09.2026 gesperrt. Wer die Windows-Software trotzdem braucht, nutzt am einfachsten **CrossOver** (Testversion).
In der CrossOver-Flasche `OHSP_Setup…exe` installieren und den COM-Port auf das Gerät legen. Dazu im Ordner `dosdevices` den Link `com5 → /dev/cu.usbmodem…` anlegen; COM5 ist in `hpcs.cfg` eingetragen.

## Entwicklung

```bash
~/.venvs/hpcs320/bin/python -m pytest -q tests     # Tests (Protokoll, Parser, Farbmetrik)
~/.venvs/hpcs320/bin/python -m hpcs probe --port simulator
```

Aufbau: `protocol.py` (Datenpakete, beide Varianten) → `device.py` (Befehle, Messablauf) → `record.py` (2912-Byte-Datensatz) → `average.py` (Mittelung) → `colorimetry.py` (eigene Berechnungen, TM-30/SSI/TLCI wie im Evaluator; `tlci.py`/`tlci_data.py` aus dem Evaluator übernommen) → `storage.py` / `export.py` / `evaluator_export.py` → `views.py` (Diagramme) + `stability.py` (Stabilitätserkennung) + `app.py` (Fenster, Steuerleiste, Aufnahme-Panel, Mess-Modi). `simulator.py` verhält sich wie das Gerät. `data/chroma.txt` und `data/sdcm.txt` (ANSI-Felder, MacAdam-Ellipsen) stammen aus dem OHSP-Installer.

## Lizenz / License

[PolyForm Noncommercial 1.0.0](LICENSE.md): free to use, modify and share for any **non-commercial** purpose. Commercial use is not permitted without written permission from the author.

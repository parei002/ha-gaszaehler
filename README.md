# Gaszähler für Home Assistant

Home-Assistant-Integration für alle, die ihren Gas- oder Fernwärmezähler **von Hand ablesen**. Du trägst nur den Zählerstand ein, der Rest wird berechnet:

- Verbrauch pro Monat, Jahr und Vorjahr (bei Gas m³ und kWh, bei Fernwärme kWh), gleichmäßig zwischen den Ablesungen verteilt
- Kosten letzter und aktueller Monat sowie Jahr (Arbeitspreis plus anteiliger Grundpreis, mit Preisänderungen ab Datum)
- Offenes Gas laut Vertragsmenge, Prognose für Jahresverbrauch und Jahreskosten, Guthaben oder Nachzahlung gegenüber den Abschlägen
- Wetterbezug über Heizgradtage: kWh pro Heizgradtag, Grundlast und Heizbedarf aus einer Regression
- Einrichtungsassistent, Eingabemaske (Datum, Zählerstand, Button), Plausibilitätsprüfung und Push-Erinnerung mit Eingabefeld für den Zählerstand
- Eigene Dashboard-Karte mit Ladebalken für die Vertragsmenge, Kacheln und Monatsdiagramm
- Wetter vom Deutschen Wetterdienst (ohne Standortübertragung) oder Open-Meteo
- CSV-Export der Tageswerte mit Temperatur und Heizgradtagen
- Zählertausch ohne Bruch im Verlauf, Import älterer Ablesungen aus einer CSV-Datei
- Geglättete Langzeitstatistiken für das **Energie-Dashboard** (statt Treppenstufen am Ablesetag)

*English: Home Assistant integration for manually read gas or district heating meters (m³ or kWh). It interpolates readings, calculates monthly consumption and costs, contract quantity, year forecast and weather-normalised consumption (heating degree days), and writes smoothed long-term statistics for the Energy dashboard. The UI is available in German and English.*

Status: Beta (0.1.0).

## Installation

**Über HACS / Marketplace**

1. Einstellungen → Marketplace (HACS) → Drei-Punkte-Menü → *Benutzerdefinierte Repositories*.
2. `https://github.com/parei002/ha-gaszaehler` mit dem Typ *Integration* hinzufügen und herunterladen.
3. Home Assistant neu starten.
4. Einstellungen → Geräte & Dienste → Integration hinzufügen → **Gaszähler**.

**Manuell:** den Ordner `custom_components/gaszaehler` nach `<config>/custom_components/` kopieren und neu starten.

## Einrichtung

Ein Assistent führt in fünf Schritten durch die Einrichtung:

| Schritt | Angaben |
|---|---|
| 1. Art des Zählers | Name und Einheit: **m³** (Gaszähler) oder **kWh** (Fernwärme, Wärmemengenzähler). Die Einheit lässt sich später nicht mehr ändern. |
| 2. Zähler und Historie | Nur bei m³: Brennwert und Zustandszahl (Gasrechnung, zusammen ergeben sie die kWh pro m³). Bei kWh entfallen sie, die Werte werden direkt verwendet. Name des Zählers. Optional: bisherige Ablesungen als CSV einfügen, z. B. `31.12.2024;12345,6` pro Zeile. |
| 3. Vertrag und Preise | Arbeitspreis (ct/kWh), Grundpreis (€/Monat), brutto oder netto mit MwSt.-Satz, Abschlag, Vertragsbeginn und -ende, Vertragsmenge (leer: aus dem Abschlag abgeleitet). Optional: ein früherer Preis mit Datum, ab dem der aktuelle gilt. |
| 4. Wetter | DWD (nächste Station, automatisch gewählt oder per Stations-ID), Open-Meteo oder keine Quelle. Optional ein eigener Außentemperatur-Sensor (hat Vorrang), Heizgrenze, Raumtemperatur, CO₂-Faktor. |
| 5. Erinnerung | Tage bis zur Erinnerung, Handy für die Push-Nachricht, Uhrzeit. |

**Fernwärme:** Bei kWh gibt es keine m³-Sensoren, Eingabefeld, Export und Statistik arbeiten in kWh. Der CO₂-Faktor ist beim Versorger zu erfragen (der Vorgabewert 0,201 gilt für Erdgas). Preise bitte als Arbeitspreis (ct/kWh) und Grundpreis eintragen. Ist die Rechnung in MWh oder GJ, vorher in kWh umrechnen.

Später änderst du alles unter *Konfigurieren* (Menü: Zähler/Vertrag, Wetter, Erinnerung).

Preise ändern sich im Lauf der Zeit: Dafür den Dienst `gaszaehler.set_price` mit einem Gültigkeitsdatum nutzen, dann behalten frühere Monate ihren alten Preis.

## Ablesungen eintragen

- **Dashboard:** Datum und Zählerstand eintragen, *Ablesung speichern* drücken.
- **Dienst:** `gaszaehler.add_reading` (zum Beispiel aus einer Automation oder per Sprachassistent).
- **Zählertausch:** `gaszaehler.replace_meter` mit Endstand des alten und Anfangsstand des neuen Zählers. Der Verbrauch bleibt durchgehend.
- **Altdaten:** `gaszaehler.import_readings` mit einer CSV im Konfigurationsordner:

```
datum;stand;zaehler;geschaetzt;hinweis
2025-01-01;15360;alt;0;Einzug
2025-07-27;16255;alt;0;Ausbau
2025-07-28;0;neu;0;Einbau
2025-12-31;623;neu;1;Schätzung des Versorgers
```

Nur `datum` und `stand` sind Pflicht. Datum als `2025-12-31` oder `31.12.2025`. Bei Zahlen gilt: Mit Komma ist das Komma der Dezimaltrenner (`15.360,5`), ohne Komma der Punkt (`15.36`). **Tausenderpunkte ohne Komma werden nicht unterstützt**, schreibe `15360` statt `15.360`. Der Parameter `unit: kwh` rechnet kWh-Werte in m³ um.

## Wie gerechnet wird

- Eine Ablesung gilt für den Tagesbeginn (00:00 Uhr) des Datums. Zwischen zwei Ablesungen wird der Verbrauch gleichmäßig auf die Tage verteilt. Monate in langen Zeiträumen ohne Ablesung (über 35 Tage) sind dadurch nur grob und im Attribut `rough` der Monatsübersicht markiert.
- Für Tage nach der letzten Ablesung wird bis gestern geschätzt (Wettermodell, sonst Durchschnitt der letzten 30 Tage). Diese Werte sind als `days_estimated` gekennzeichnet. Die Langzeitstatistiken enthalten nur gemessene Zeiträume.
- Heizgradtage nach VDI 3807: Unter der Heizgrenze (Standard 15 °C) zählt die Differenz zur Raumtemperatur (Standard 20 °C). Das Wettermodell `m³ = Grundlast · Tage + Heizbedarf · Gradtage` wird über die Zeiträume zwischen den Ablesungen angepasst. Zuverlässig wird es ab etwa sechs Zeiträumen ab fünf Tagen Länge. Prognosen nutzen dann das typische Wetter früherer Jahre.
- Der Jahresprognose-Sensor nennt im Attribut `method`, womit gerechnet wurde: `hdd` (Wettermodell), `vorjahr` (Vorjahr skaliert) oder `linear`.
- Guthaben ist positiv, Nachzahlung negativ. Der Abschlag zählt ab seinem Fälligkeitstag (einstellbar).

## Energie-Dashboard

Die Integration schreibt drei Langzeitstatistiken, die das Energie-Dashboard gleichmäßig verteilt darstellt:

- `gaszaehler:gas_verbrauch_m3` und `gaszaehler:gas_verbrauch_kwh`
- `gaszaehler:gas_kosten` (inklusive anteiligem Grundpreis)

Einstellungen → Dashboards → Energie → Gasverbrauch hinzufügen → die Statistik *Gasverbrauch (Ablesungen, kWh)* wählen, bei den Kosten *Gaskosten (Ablesungen)*. Beim Anhängen einer neuen Ablesung wird nur der neue Abschnitt geschrieben, bei Import, Löschen oder Preisänderung alles neu (kann je nach Rechner eine Weile im Hintergrund dauern). Alte Statistikzeilen werden nie gelöscht. Wenn du den ersten Stand entfernst, bleiben die Zeilen davor stehen.

## Dashboard-Karte

Die Integration bringt eine eigene Karte mit, die ohne weitere Installation und ohne Konfiguration geladen wird (bei Bedarf einmal den Browser-Cache leeren):

```yaml
type: custom:gaszaehler-card
title: Gas
```

Sie zeigt Kacheln für Verbrauch, Kosten, Guthaben oder Nachzahlung und Heizeffizienz (umschaltbar zwischen Monat und Jahr), Ladebalken für die Vertragsmenge dieses Jahres, die Prognose bis Jahresende und die gesamte Laufzeit, ein Vergleich der letzten zwölf Monate mit dem Vorjahr (umschaltbar zwischen roh und wetterbereinigt, Letzteres als kWh pro Heizgradtag für Monate mit mindestens 100 Kd) und ein Eingabefeld für den neuen Zählerstand. Die Entitäten werden automatisch gefunden. Einzelne lassen sich mit `entities: {schlüssel: sensor.xyz}` überschreiben. Die Gestaltung orientiert sich an der Statistik-Karte des Projekts *Energy Cockpit*, ohne dessen Code zu verwenden.

Weitere Beispiele (Verlauf, Vorjahresvergleich) liegen in [`dashboard/gaszaehler_dashboard.yaml`](dashboard/gaszaehler_dashboard.yaml) und [`dashboard/apexcharts_monatsvergleich.yaml`](dashboard/apexcharts_monatsvergleich.yaml).

## Erinnerung zum Ablesen

Ist im Assistenten ein Handy gewählt (Companion-App), schickt die Integration zur eingestellten Uhrzeit eine Push-Nachricht, sobald die letzte Ablesung mindestens so viele Tage zurückliegt wie eingestellt, höchstens einmal pro Tag. Die Nachricht hat ein **Eingabefeld**: Du tippst den Zählerstand direkt dort ein (`2195,4`), er wird mit dem heutigen Datum gespeichert, und eine Rückmeldung bestätigt ihn. Ohne Handy lässt sich der Binärsensor *Ablesung fällig* für eine eigene Automation nutzen.

## Dienste

| Dienst | Zweck |
|---|---|
| `gaszaehler.add_reading` | Ablesung speichern oder ersetzen |
| `gaszaehler.delete_reading` | Ablesung löschen |
| `gaszaehler.replace_meter` | Zählertausch erfassen |
| `gaszaehler.import_readings` | CSV importieren |
| `gaszaehler.set_price` | Preis ab einem Datum festlegen |
| `gaszaehler.refresh_statistics` | Alles neu berechnen und Statistiken neu schreiben |
| `gaszaehler.export_data` | Ablesungen oder Tageswerte (Verbrauch, Temperatur, Heizgradtage, Kosten) als CSV schreiben, z. B. für Excel oder XLSTAT |
| `gaszaehler.send_reminder` | Push-Erinnerung sofort senden |

Ein Zählerstand darf nicht unter den vorherigen desselben Zählers fallen und nicht in der Zukunft liegen. Ein Sprung auf mehr als das 1,5-Fache der bisher höchsten Tagesrate erzeugt eine Warnung im Log und im Attribut `warning` des Sensors *Tage seit letzter Ablesung*.

## Datenschutz

Ablesungen, Preise und zwischengespeicherte Temperaturen bleiben lokal in `.storage`. Beim DWD werden nur die öffentliche Stationsliste und das Archiv der Station als Datei geladen, dein Standort verlässt Home Assistant nicht. Open-Meteo erhält (nur wenn gewählt) Zeitraum und den auf zwei Nachkommastellen gerundeten Standort, Daten: [Open-Meteo.com](https://open-meteo.com/), CC BY 4.0. Wetterdaten des DWD: [Deutscher Wetterdienst, Open Data](https://opendata.dwd.de/).

## Entwicklung

```
pip install -r requirements_test.txt
pytest
```

Die Rechenlogik steckt in `custom_components/gaszaehler/calc.py` ohne Home-Assistant-Abhängigkeit.

## Lizenz

MIT

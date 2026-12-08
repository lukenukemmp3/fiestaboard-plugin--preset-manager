# fiestaboard-plugin--preset-manager

[English](README.md)

Preset-Verwaltung für [FiestaBoard](https://fiestaboard.app). Layouts mit festem Text, Farben und Slots anlegen und per API befüllen. Arbeitet mit Listen, Mappings und Pixelart aus dem [Library Manager](https://github.com/lukenukemmp3/fiestaboard-plugin--library-manager).

Unterstützte Geräte: Vestaboard Flagship (6 × 22) und LaMetric TIME (1 × 9, mit dem [LaMetric-TIME-Output](https://github.com/lukenukemmp3/fiestaboard-output--lametric-time)).

## Installation

In FiestaBoard ein Plugin per Git-URL installieren:

```
https://github.com/lukenukemmp3/fiestaboard-plugin--preset-manager
```

Branch leer lassen für die stabile Version oder `beta` für den neuesten Stand. Optional, aber empfohlen: zusätzlich den Library Manager installieren.

## Presets

Jedes Preset hat einen **Key**, einen **Namen**, ein **Gerät**, ein **Layout**, **Standardfarben**, die Option, Textblöcke vertikal zu zentrieren, und optional **Mappings**.

Auf der **LaMetric TIME** hat ein Preset eine Zeile mit 9 Kacheln, Slots werden zentriert, außer das Layout sagt `:l` oder `:r` (die Uhr zentriert ebenfalls), und es kann ein **LaMetric icon** haben (seine Nummer ohne vorangestellten Buchstaben, z. B. `2867`), das der LaMetric-Output neben dem Text zeigt. Pixelart gibt es dort nicht. Die Einstellungen zeigen nur passende Felder: für die LaMetric keine Standardfarben und keine vertikale Zentrierung, das LaMetric-Icon nur dort.

### Layout-Syntax

| Syntax | Bedeutung |
|---|---|
| beliebiges Zeichen | fester Text, 1 Kachel |
| Leerzeichen | leere Kachel |
| `{63}`–`{71}`, `{red}` … `{black}` | feste Farbe |
| `[P1]`–`[P6]` | Farbe aus dem Aufruf bzw. den Standardfarben (zyklisch verteilt) |
| `[1]` | Slot für Variable 1 bis zum Zeilenende |
| `[1:14]` | Slot, 14 Kacheln breit |
| `[1:14:c]` | ausgerichtet: `l` links, `c` Mitte, `r` rechts |
| gleicher Slot in mehreren Zeilen | Textblock mit Umbruch |

## Verwendung

1. Preset rendern:

   ```
   POST /v1/plugins/preset_manager/receive
   {"key": "standard", "vars": ["Hallo", "Welt"], "colors": ["orange", "white"]}
   ```

   `colors` ist optional; ohne gelten die Standardfarben des Presets. Das Ergebnis wird pro Gerät gespeichert und übersteht Neustarts: Ein Vestaboard-Preset ersetzt nicht das letzte LaMetric-Preset, und jedes Board zeigt das letzte Preset für sein Gerät. Pixelart gilt für alle Vestaboards.

2. Anzeigen:

   ```
   POST /v1/boards/<board>/message
   {"plugin_id": "preset_manager"}
   ```


### Was jedes Board zeigt

Jedes Mal, wenn ein Board Inhalt des Preset Managers zeigt, merkt sich das Plugin das unter dem Schlüssel des Boards. `GET /v1/plugins/preset_manager/data` (ohne Board) liefert das in `boards`:

```json
"boards": [
  {"board_key": "flagship", "type": "preset", "key": "standard", "name": "Standard",
   "timestamp": "2026-12-08T18:00:00+01:00", "shown_at": "2026-12-08T18:00:01+01:00"}
]
```

FiestaBoard verrät Plugins nur die Art des Boards (`board_key`: Gerätetyp, ggf. mit Größe und Display), nicht welches Board genau, deshalb teilen sich Boards derselben Art einen Eintrag. `type` ist `preset` oder `pixelart` (bei `random` steht in `key` die geloste Pixelart). `timestamp` ist der Empfangszeitpunkt, `shown_at` der Zeitpunkt der ersten Anzeige. Ein neuer `timestamp` heißt: Es wurde etwas Neues gesendet. Die Liste bleibt über Neustarts erhalten.

## Listen und Mappings

Eine Variable kann den Library Manager nutzen:

| Variable | Ergebnis |
|---|---|
| `[list:zitate]` | Zufallseintrag aus Liste `zitate` |
| `[list:heimkehr\|Anna\|Ben]` | Zufallseintrag, `{1}` → Anna, `{2}` → Ben (fehlende Werte bleiben leer, überzählige werden ignoriert) |
| `[map:bundesliga\|FC Schalke 04]` | Wert dieses Schlüssels aus Mapping `bundesliga`; ohne Treffer der Schlüssel selbst |

### Automatische Mappings

**Mappings** (pro Preset) wendet Mappings automatisch auf alle Variablen an, ohne Syntax:

- leer: keine
- **All mappings**: alle Mappings der Bibliothek (bei doppeltem Schlüssel gewinnt das erste Mapping)
- ein oder mehrere Mappings: nur diese, in der gewählten Reihenfolge (das erste gewinnt)

**Replace** legt fest, wie ersetzt wird:

- **Whole value only** (Standard): Eine Variable wird nur ersetzt, wenn sie als Ganzes einem Schlüssel entspricht – `Borussia Dortmund` → `BVB`.
- **Every occurrence**: Jeder Treffer im Text wird ersetzt – `Heute: Borussia Dortmund` → `Heute: BVB`. Längere Schlüssel gehen vor, ersetzt werden nur ganze Wörter (`Bayern` ändert nichts an `Bayernliga`).

Groß-/Kleinschreibung und überflüssige Leerzeichen spielen keine Rolle. Variablen mit `[list:…]` oder `[map:…]` werden nicht automatisch gemappt.

## Pixelart

Pixelart aus dem Library Manager wird ohne Preset angezeigt:

```
POST /v1/plugins/preset_manager/receive
{"art": "ballons"}
```

oder zufällig:

```
{"art": "random"}
{"art": "random", "category": "rainbows", "exclude": ["regenbogen1"]}
```

Danach wie oben per `message` anzeigen. Gespeichert wird nur die ID: Die Variante für das Gerät des Boards (Vestaboard Flagship oder Note) wird erst beim Aktualisieren des Boards gewählt, ein Aufruf zeigt also auf jedem Board die passende Version. Gibt es eine ID nicht für das Gerät des Boards, meldet das Board einen Fehler und bleibt unverändert. Bei `random` wird pro Board beim ersten Anzeigen gelost; das Ergebnis bleibt bis zum nächsten `receive`. `GET /v1/plugins/preset_manager/data` liefert danach dieses Ergebnis in `key` (bei mehreren Boards das zuletzt geloste).

## Template-Variablen

| Variable | Inhalt |
|---|---|
| `{{preset_manager.type}}` | `preset` oder `pixelart` |
| `{{preset_manager.key}}` | Key des Presets bzw. ID der Pixelart |
| `{{preset_manager.name}}` | deren Name |
| `{{preset_manager.timestamp}}` | Zeitpunkt des letzten receive |
| `{{preset_manager.icon}}` | LaMetric-Icon des letzten Presets (leer, wenn keins) |

## Sprache

**Language of messages** stellt Prüf- und Fehlermeldungen auf Englisch oder Deutsch. Das Einstellungsformular selbst ist englisch.

## Lizenz

MIT

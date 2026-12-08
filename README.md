# fiestaboard-plugin--preset-manager

[Deutsch](README.de.md)

A preset management tool for [FiestaBoard](https://fiestaboard.app). Define layouts with fixed text, colours and slots, then fill them via API. Works with lists, mappings and Pixelart from [Library Manager](https://github.com/lukenukemmp3/fiestaboard-plugin--library-manager).

Supported devices: Vestaboard Flagship (6 × 22) and LaMetric TIME (1 × 9, with [LaMetric TIME output](https://github.com/lukenukemmp3/fiestaboard-output--lametric-time)).

## Install

In FiestaBoard, install a plugin from a git URL:

```
https://github.com/lukenukemmp3/fiestaboard-plugin--preset-manager
```

Leave the branch empty for the stable version, or use `beta` for the latest changes. Optional but recommended: install Library Manager as well.

## Presets

Each preset has a **key**, a **name**, a **device**, a **layout**, **default colours**, the option to centre text blocks vertically, and optional **mappings**.

On **LaMetric TIME** a preset is one row of 9 tiles, its slots are centred unless the layout says `:l` or `:r` (the clock centres too), and it can have a **LaMetric icon** (its number without leading letter, e.g. `2867`), which the LaMetric output shows next to the text. Pixelart is not available there. The settings show only the fields that apply: no default colours or vertical centring for LaMetric, the LaMetric icon only there.

### Layout syntax

| Syntax | Meaning |
|---|---|
| any character | fixed text, 1 tile |
| space | blank tile |
| `{63}`–`{71}`, `{red}` … `{black}` | fixed colour |
| `[P1]`–`[P6]` | colour from the request or the preset's default colours (distributed cyclically) |
| `[1]` | slot for variable 1 up to the end of the row |
| `[1:14]` | slot 14 tiles wide |
| `[1:14:c]` | aligned: `l` left, `c` centre, `r` right |
| same slot in several rows | text block with word wrap |

## Usage

1. Render a preset:

   ```
   POST /v1/plugins/preset_manager/receive
   {"key": "standard", "vars": ["Hello", "World"], "colors": ["orange", "white"]}
   ```

   `colors` is optional; without it the preset's default colours are used. The result is stored per device and survives restarts: a Vestaboard preset does not replace the last LaMetric preset, and each board shows the latest preset for its device. Pixelart goes to every Vestaboard.

2. Show it:

   ```
   POST /v1/boards/<board>/message
   {"plugin_id": "preset_manager"}
   ```

### What each board shows

Every time a board shows Preset Manager content, the plugin notes it under the board's key. `GET /v1/plugins/preset_manager/data` (no board) lists this in `boards`:

```json
"boards": [
  {"board_key": "flagship", "type": "preset", "key": "standard", "name": "Standard",
   "timestamp": "2026-12-08T18:00:00+01:00", "shown_at": "2026-12-08T18:00:01+01:00"}
]
```

FiestaBoard tells plugins only the board's kind (`board_key`: device type, maybe with size and display), not which physical board it is, so boards of the same kind share one entry. `type` is `preset` or `pixelart` (for `random`, `key` is the Pixelart drawn). `timestamp` is when the content was received, `shown_at` when it was first shown. A new `timestamp` means something new was sent. The list survives restarts.

## Lists and mappings

A variable can use the Library Manager:

| Variable | Result |
|---|---|
| `[list:quotes]` | random entry of list `quotes` |
| `[list:welcome\|Anna\|Ben]` | random entry, `{1}` → Anna, `{2}` → Ben (missing values stay empty, extra values are ignored) |
| `[map:bundesliga\|FC Schalke 04]` | value of that key in mapping `bundesliga`; the key itself if there is no match |

### Automatic mappings

**Mappings** (per preset) applies mappings to every variable automatically, without any syntax:

- empty: none
- **All mappings**: every mapping in the library (first mapping wins on duplicate keys)
- one or more mappings: only these, in the order selected (first wins)

**Replace** decides how:

- **Whole value only** (default): a variable is replaced only if it matches a key as a whole – `Borussia Dortmund` → `BVB`.
- **Every occurrence**: every match inside the text is replaced – `Today: Borussia Dortmund` → `Today: BVB`. Longer keys win over shorter ones, and only whole words are replaced (`Bayern` does not touch `Bayernliga`).

Matching ignores case and surplus spaces. Variables using `[list:…]` or `[map:…]` are not mapped automatically.

## Pixelart

Pixelart from Library Manager is shown without a preset:

```
POST /v1/plugins/preset_manager/receive
{"art": "ballons"}
```

or at random:

```
{"art": "random"}
{"art": "random", "category": "rainbows", "exclude": ["regenbogen1"]}
```

Then show it with `message` as above. Only the ID is stored: the variant for the board's device (Vestaboard Flagship or Note) is picked when the board is updated, so one call shows the right version on every board. If an ID has no variant for the board's device, the board shows an error and stays unchanged. With `random`, the pick is made per board when it is first shown and stays until the next `receive`. Reading `GET /v1/plugins/preset_manager/data` afterwards returns that pick in `key` (the latest one, if several boards drew).

## Template variables

| Variable | Content |
|---|---|
| `{{preset_manager.type}}` | `preset` or `pixelart` |
| `{{preset_manager.key}}` | key of the preset or ID of the Pixelart |
| `{{preset_manager.name}}` | its name |
| `{{preset_manager.timestamp}}` | time of the last receive |
| `{{preset_manager.icon}}` | LaMetric icon of the last preset (empty if none) |

## Language

**Language of messages** switches validation and error messages between English and German. The settings form itself is English.

## License

MIT

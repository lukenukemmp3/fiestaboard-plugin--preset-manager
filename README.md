# fiestaboard-plugin--preset-manager

A preset management tool for [FiestaBoard](https://fiestaboard.app). Define layouts with fixed text, colours and slots, then fill them via API.

Currently supported device: Vestaboard Flagship (6 × 22).

## Install

In FiestaBoard, install a plugin from a git URL:

```
https://github.com/lukenukemmp3/fiestaboard-plugin--preset-manager
```

Optional: install [Library Manager](https://github.com/lukenukemmp3/fiestaboard-plugin--library-manager) to use lists in presets.

## Presets

Each preset has a **key**, a **name**, a **device**, a **layout**, **default colours** and the option to centre text blocks vertically.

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

   `colors` is optional; without it the preset's default colours are used. The result is stored and survives restarts.

2. Show it:

   ```
   POST /v1/boards/<board>/message
   {"plugin_id": "preset_manager"}
   ```

### Lists

A variable written as `[list:<id>|a|b]` is replaced by a random entry from the Library Manager list `<id>`; `{1}` in the entry becomes `a`, `{2}` becomes `b`. Placeholders without a value stay empty, extra values are ignored.

### Template variables

`{{preset_manager.key}}` and `{{preset_manager.timestamp}}` describe the last rendered preset.

## License

MIT

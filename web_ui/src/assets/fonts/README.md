# Fonts, vendored

The web UI ships its icon font itself, so no page loads an icon font
from Google Fonts (gain#2641). Roboto and the Noto faces still load from
Google Fonts.

Material Symbols draws by ligature. The text of an element with the
class `material-symbols-outlined` is the name of the icon, and the font
substitutes the glyph for the name. Until the font arrives, or when the
font has no glyph for a name, the browser draws the name as a word.

## Contents

| File | What it is |
| --- | --- |
| `material-symbols-outlined-v391.woff2` | Material Symbols Outlined, Google Fonts release `v391`, subset to the icons that the web UI draws (21,640 bytes, against about 4 MB for the whole family). Variable across `FILL`, `GRAD`, `opsz` and `wght` |
| `LICENSE-Material-Symbols.txt` | Apache License 2.0 |

`src/styles.css` declares the face with an `@font-face` rule and holds
the `.material-symbols-outlined` class rule. The class rule turns on the
`liga` feature. Without the feature, each icon draws as its name.

The build copies this directory to `/assets/fonts/` unhashed.
`httpd.conf` makes a browser revalidate each file under `/assets/`, so
a refreshed subset reaches the browsers after a deploy under the same
file name.

## Which glyphs

`src/icon-font.spec.ts` is the authority. Its `ICON_NAMES` is the
hand-written set of icon names that the UI can draw. The spec scans the
templates and the component code and asserts that the scan equals
`ICON_NAMES`. It also decodes the `GSUB` ligature table of the woff2 and
asserts that the ligatures equal `ICON_NAMES`, apart from `ALIASES`.
The Google subsetter adds every ligature name of a requested glyph, for
example `clear` for the glyph of `close`, and `ALIASES` lists those
names.

## Provenance

The file is what Google Fonts serves a current Chromium for the
stylesheet in the recipe below, unmodified.

- Source: <https://fonts.google.com/icons>, repository
  <https://github.com/google/material-design-icons>.
- Licence: Apache-2.0, in `LICENSE-Material-Symbols.txt`.

SHA-256 at vendoring (2026-12-13):

- `material-symbols-outlined-v391.woff2`
  `b3c0261c52aa389a37b52988a452f154178f06b390a78992a11af294f54d833a`

## Refreshing, or adding a glyph

Google Fonts serves a `woff2` only to a browser that accepts one, so
fetch the stylesheet with the `User-Agent` of a browser. The
`@font-face` rule of the stylesheet names the file URL on
`fonts.gstatic.com`.

```bash
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36'

# `icon_names` is the subset, in alphabetical order. The list must equal
# ICON_NAMES in src/icon-font.spec.ts: add a new icon to both in one change.
curl -sS -A "$UA" 'https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:opsz,wght,FILL,GRAD@20..48,100..700,0..1,-50..200&icon_names=add,article,check,circle,close,delete,download,draft,edit,edit_note,file_download_off,grain,info,keyboard_arrow_down,keyboard_arrow_up,menu,menu_open,more_horiz,open_in_new,right_panel_open,save,save_as,settings,task_alt,unfold_more,warning&display=block'

# Then fetch the url() that the stylesheet names:
curl -sS -o material-symbols-outlined-v391.woff2 '<url from the stylesheet>'
sha256sum material-symbols-outlined-v391.woff2     # update the digest above
```

After the refresh, run `npx ng test --watch=false` in `web_ui`. If the
spec reports a new alias, add the alias to `ALIASES`.

If the release number in the URL changed (`v391`), rename the file and
change the name in these places:

- the `src` of the `@font-face` rule in `src/styles.css`
- `ICON_FONT_FILE` in `src/icon-font.spec.ts`
- `ICON_FONT_PATH` in `src/httpd-conf.spec.ts`
- the table and the digest above

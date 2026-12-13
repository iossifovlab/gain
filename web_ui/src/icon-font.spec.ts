/**
 * The icon font of the web UI (iossifovlab/gain#2641).
 *
 * Material Symbols draws by ligature: the text of an element with the
 * class `material-symbols-outlined` is the name of the icon, and the
 * font substitutes the glyph for that name. A name that the font has no
 * ligature for draws as a word. So the web UI ships its own subset of
 * the font, and these specs hold the subset to the icon names that the
 * UI can draw.
 *
 * `ICON_NAMES` is written by hand on purpose. The scan of the templates
 * must equal it, not only be covered by the font: a broken scan finds
 * nothing, and a containment check passes on nothing (gain#1400).
 */
import { createHash } from 'node:crypto';
import * as fs from 'fs';
import * as path from 'path';

import { ligaturesIn, variationAxesOf } from './woff2';

/** The class that makes an element draw its text as an icon. */
const ICON_CLASS = 'material-symbols-outlined';

/**
 * Every icon name that the UI can draw. `close` and `menu` come from the
 * `menuOpen` binding of `AppComponent`. `unfold_more`,
 * `keyboard_arrow_up` and `keyboard_arrow_down` come from `getSortIcon()`
 * of the single-annotation report.
 */
const ICON_NAMES = new Set([
  'add',
  'article',
  'check',
  'circle',
  'close',
  'delete',
  'download',
  'draft',
  'edit',
  'edit_note',
  'file_download_off',
  'grain',
  'info',
  'keyboard_arrow_down',
  'keyboard_arrow_up',
  'menu',
  'menu_open',
  'more_horiz',
  'open_in_new',
  'right_panel_open',
  'save',
  'save_as',
  'settings',
  'task_alt',
  'unfold_more',
  'warning',
]);

/**
 * Names that the subset answers to and that no template draws. Google's
 * subsetter adds every ligature name of a requested glyph: `clear` is
 * the glyph of `close`, and `warning_amber` is the glyph of `warning`.
 */
const ALIASES = new Set([
  'clear',
  'create',
  'delete_outline',
  'file_download',
  'get_app',
  'insert_drive_file',
  'launch',
  'mode',
  'mode_edit',
  'mode_edit_outline',
  'note',
  'report_problem',
  'save_alt',
  'warning_amber',
]);

// The test builder bundles the specs, so `__dirname` is not the directory of
// this file. The builder runs from the root of web_ui.
const WEB_UI = process.cwd();
const APP_DIR = path.resolve(WEB_UI, 'src', 'app');

/** The subset of Material Symbols Outlined that the web UI ships. */
const ICON_FONT_FILE = path.resolve(WEB_UI, 'src', 'assets', 'fonts', 'material-symbols-outlined-v391.woff2');

/** The global styles of the web UI, as `angular.json` names them. */
const GLOBAL_STYLES = path.resolve(WEB_UI, 'src', 'styles.css');

/** The page that loads the app. */
const INDEX_HTML = path.resolve(WEB_UI, 'src', 'index.html');

/** A Google Fonts stylesheet of an icon font: Material Symbols or the old Material Icons. */
const GOOGLE_ICON_FONT = /fonts\.googleapis\.com\/[^"'\s)]*family=Material\+(?:Symbols|Icons)/;

/** The family name that the `@font-face` and the class rule share. */
const ICON_FAMILY = 'Material Symbols Outlined';

/** A Material Symbols icon name: lowercase words joined by underscores. */
const ICON_NAME = /^[a-z][a-z0-9_]*$/;

/**
 * An opening tag. Its attributes can span lines. A quoted attribute
 * value can hold a `>`, so the pattern reads quoted values whole.
 */
const OPENING_TAG = /<([a-zA-Z][\w-]*)((?:\s+[^\s=>"'/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'))?)*)\s*>/g;

/** A static `class` attribute, not a `[class]` binding. */
const CLASS_ATTRIBUTE = /(?:^|\s)class\s*=\s*"([^"]*)"/;

/** An Angular interpolation that is the whole text of an element. */
const INTERPOLATION = /^\{\{([\s\S]*)\}\}$/;

/** A call of a component method in a template expression: `getSortIcon(...)`. */
const METHOD_CALL = /\b([a-zA-Z_]\w*)\s*\(([^()]*)\)/g;

/**
 * A string literal that an expression can yield: the operand of
 * `return`, or a branch of a `? :` conditional. A literal in a
 * comparison, like `=== 'asc'`, is not a result.
 */
const RESULT_LITERAL = /(?:\breturn|\?|:)\s*'([^'\\]*)'/g;

function filesUnder(dir: string, suffix: string): string[] {
  return fs.readdirSync(dir, { recursive: true, encoding: 'utf8' })
    .filter((name) => name.endsWith(suffix) && !name.endsWith('.spec.ts'))
    .map((name) => path.join(dir, name))
    .sort();
}

/** The body of the method `name` of the component code, braces included. */
function methodBody(code: string, name: string, file: string): string {
  const head = new RegExp(`\\b${name}\\s*\\([^)]*\\)\\s*(?::\\s*[\\w<>\\[\\] |]+)?\\s*\\{`).exec(code);
  if (!head) {
    throw new Error(`${file}: no method ${name}() for an icon name`);
  }
  let depth = 0;
  for (let i = head.index + head[0].length - 1; i < code.length; i++) {
    if (code[i] === '{') {
      depth++;
    } else if (code[i] === '}' && --depth === 0) {
      return code.slice(head.index, i + 1);
    }
  }
  throw new Error(`${file}: the body of ${name}() does not end`);
}

/** One rule of a stylesheet: its prelude and its declarations. */
interface CssRule {
  prelude: string;
  declarations: Map<string, string>;
}

/** The flat rules of a stylesheet. A rule nested in `@media` is not read. */
function rulesOf(css: string): CssRule[] {
  const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, '');
  return [...withoutComments.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((rule) => ({
    prelude: rule[1].trim(),
    declarations: new Map(
      rule[2].split(';')
        .map((declaration) => declaration.split(/:(.*)/s))
        .filter((parts) => parts.length > 1)
        .map(([name, value]) => [name.trim(), value.trim().replace(/\s+/g, ' ')]),
    ),
  }));
}

function unquoted(value: string | undefined): string | undefined {
  return value?.replace(/^(["'])(.*)\1$/, '$2');
}

/** The file that a root-relative url of the built app serves from `src/`. */
function sourceFileOfUrl(url: string): string {
  return path.resolve(WEB_UI, 'src', url.replace(/^\//, ''));
}

function resultLiterals(expression: string): string[] {
  return [...expression.matchAll(RESULT_LITERAL)].map((match) => match[1]);
}

/** The icon names that an interpolation can yield, through the component code. */
function namesOfInterpolation(expression: string, code: string, file: string): string[] {
  const names: string[] = [];
  const rest = expression.replace(METHOD_CALL, (_call, method: string) => {
    names.push(...resultLiterals(methodBody(code, method, file)));
    return '';
  });
  names.push(...resultLiterals(` return ${rest.trim()}`));
  return names;
}

/** The icon names that one template can draw. */
function namesOfTemplate(file: string): string[] {
  const template = fs.readFileSync(file, 'utf8');
  const codeFile = file.replace(/\.html$/, '.ts');
  const code = fs.existsSync(codeFile) ? fs.readFileSync(codeFile, 'utf8') : '';
  const names: string[] = [];
  for (const tag of template.matchAll(OPENING_TAG)) {
    const classes = CLASS_ATTRIBUTE.exec(tag[2])?.[1].split(/\s+/) ?? [];
    if (!classes.includes(ICON_CLASS)) {
      continue;
    }
    const start = tag.index + tag[0].length;
    const end = template.indexOf(`</${tag[1]}`, start);
    const text = template.slice(start, end).replace(/<[^>]*>/g, '').trim();
    const interpolation = INTERPOLATION.exec(text);
    const found = interpolation ? namesOfInterpolation(interpolation[1], code, file) : [text];
    if (found.length === 0 || !found.every((name) => ICON_NAME.test(name))) {
      throw new Error(`${file}: cannot read an icon name from ${JSON.stringify(text)}`);
    }
    names.push(...found);
  }
  return names;
}

/** Every icon name that the templates of the web UI can draw. */
function iconNamesTheUiCanDraw(): Set<string> {
  return new Set(filesUnder(APP_DIR, '.html').flatMap(namesOfTemplate));
}

describe('the icon names of the web UI', () => {
  it('are the names that a scan of the templates and of the component code finds', () => {
    expect(iconNamesTheUiCanDraw()).toStrictEqual(ICON_NAMES);
  });

  it('are the ligatures of the shipped font, without its aliases', () => {
    const ligatures = ligaturesIn(fs.readFileSync(ICON_FONT_FILE));

    expect(new Set([...ligatures].filter((name) => !ALIASES.has(name)))).toStrictEqual(ICON_NAMES);
  });
});

describe('the shipped icon font', () => {
  it('keeps the variable axes that the styles set', () => {
    // `.pipeline-status-icon` sets FILL, wght, GRAD and opsz.
    const axes = variationAxesOf(fs.readFileSync(ICON_FONT_FILE));

    expect(axes).toStrictEqual(new Set(['FILL', 'wght', 'GRAD', 'opsz']));
  });
});

describe('the global styles', () => {
  const rules = rulesOf(fs.readFileSync(GLOBAL_STYLES, 'utf8'));

  it('declare the icon face from the shipped woff2', () => {
    const faces = rules.filter(
      (rule) => rule.prelude === '@font-face' && unquoted(rule.declarations.get('font-family')) === ICON_FAMILY);
    const urls = faces.map((face) => /url\(\s*(["']?)([^"')]+)\1\s*\)/.exec(face.declarations.get('src') ?? '')?.[2]);

    expect(urls.map((url) => url && sourceFileOfUrl(url))).toStrictEqual([ICON_FONT_FILE]);
  });

  it('turn the ligatures on for the icon class', () => {
    // Without the liga feature an icon draws as its name. Any letter-spacing
    // but normal turns the ligatures off too.
    const iconRules = rules.filter((rule) => rule.prelude === `.${ICON_CLASS}`);

    expect(iconRules).toHaveLength(1);
    expect(unquoted(iconRules[0].declarations.get('font-family'))).toBe(ICON_FAMILY);
    expect(unquoted(iconRules[0].declarations.get('font-feature-settings'))).toBe('liga');
    expect(iconRules[0].declarations.get('letter-spacing')).toBe('normal');
  });
});

describe('the icon font', () => {
  it.each([
    ['index.html', INDEX_HTML],
    ['the global styles', GLOBAL_STYLES],
  ])('is not loaded from Google Fonts by %s', (_name, file) => {
    expect(fs.readFileSync(file, 'utf8')).not.toMatch(GOOGLE_ICON_FONT);
  });

  it('leaves the Google Fonts preconnects for the text faces', () => {
    // Roboto and the Noto faces still load from Google Fonts.
    const page = fs.readFileSync(INDEX_HTML, 'utf8');

    expect(page).toMatch(/<link\s+rel="preconnect"\s+href="https:\/\/fonts\.googleapis\.com"/);
    expect(page).toMatch(/<link\s+rel="preconnect"\s+href="https:\/\/fonts\.gstatic\.com"/);
  });
});

describe('the README beside the icon font', () => {
  const fontsDir = path.dirname(ICON_FONT_FILE);
  const readme = (): string => fs.readFileSync(path.join(fontsDir, 'README.md'), 'utf8');

  it('gives the SHA-256 of the shipped woff2', () => {
    const digest = createHash('sha256').update(fs.readFileSync(ICON_FONT_FILE)).digest('hex');

    expect(readme()).toContain(digest);
  });

  it('gives the subset recipe with the icon names', () => {
    // Google Fonts wants the names of icon_names= in alphabetical order.
    const names = /icon_names=([a-z0-9_,]+)/.exec(readme())?.[1].split(',');

    expect(names).toStrictEqual([...ICON_NAMES].sort());
  });

  it('sits beside the Apache-2.0 licence of Material Symbols', () => {
    const licence = fs.readFileSync(path.join(fontsDir, 'LICENSE-Material-Symbols.txt'), 'utf8');

    expect(licence).toContain('Apache License');
    expect(licence).toContain('Version 2.0, January 2004');
  });
});

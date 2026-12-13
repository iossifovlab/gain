/**
 * Read what a WOFF2 font can draw, with Node built-ins only
 * (iossifovlab/gain#2641).
 *
 * A WOFF2 file compresses all its tables in one brotli stream. The
 * tables that these helpers read, `cmap`, `GSUB` and `fvar`, are stored
 * untransformed, so each one is a plain OpenType table in that stream.
 * Only the specs import this module: it needs `node:zlib`.
 */
import { brotliDecompressSync } from 'node:zlib';

/** The tags that a WOFF2 table directory names by index (WOFF2 spec, 5.1). */
const KNOWN_TAGS = [
  'cmap', 'head', 'hhea', 'hmtx', 'maxp', 'name', 'OS/2', 'post', 'cvt ', 'fpgm', 'glyf', 'loca', 'prep',
  'CFF ', 'VORG', 'EBDT', 'EBLC', 'gasp', 'hdmx', 'kern', 'LTSH', 'PCLT', 'VDMX', 'vhea', 'vmtx', 'BASE',
  'GDEF', 'GPOS', 'GSUB', 'EBSC', 'JSTF', 'MATH', 'CBDT', 'CBLC', 'COLR', 'CPAL', 'SVG ', 'sbix', 'acnt',
  'avar', 'bdat', 'bloc', 'bsln', 'cvar', 'fdsc', 'feat', 'fmtx', 'fvar', 'gvar', 'hsty', 'just', 'lcar',
  'mort', 'morx', 'opbd', 'prop', 'trak', 'Zapf', 'Silf', 'Glat', 'Gloc', 'Feat', 'Sill',
];

const WOFF2_SIGNATURE = 0x774f4632;
const WOFF2_HEADER_SIZE = 48;
const ARBITRARY_TAG = 63;

/** `GSUB` lookup types: 4 is a ligature substitution, 7 an extension around another lookup. */
const LIGATURE_LOOKUP = 4;
const EXTENSION_LOOKUP = 7;

function readTag(data: Buffer, offset: number): string {
  return data.toString('latin1', offset, offset + 4);
}

/** The WOFF2 variable-length integer at `offset`, and the offset after it. */
function readUIntBase128(data: Buffer, offset: number): [number, number] {
  let value = 0;
  for (let i = 0; i < 5; i++) {
    const byte = data[offset + i];
    value = value * 128 + (byte & 0x7f);
    if ((byte & 0x80) === 0) {
      return [value, offset + i + 1];
    }
  }
  throw new Error('woff2: a UIntBase128 is longer than 5 bytes');
}

/** Every table of a WOFF2 file, as stored in its brotli stream, by tag. */
export function woff2Tables(woff2: Buffer): Map<string, Buffer> {
  if (woff2.readUInt32BE(0) !== WOFF2_SIGNATURE) {
    throw new Error('woff2: no wOF2 signature');
  }
  const numTables = woff2.readUInt16BE(12);
  const compressedSize = woff2.readUInt32BE(20);
  const entries: { tag: string; length: number }[] = [];
  let offset = WOFF2_HEADER_SIZE;
  for (let i = 0; i < numTables; i++) {
    const flags = woff2[offset++];
    let tag: string;
    if ((flags & 0x3f) === ARBITRARY_TAG) {
      tag = readTag(woff2, offset);
      offset += 4;
    } else {
      tag = KNOWN_TAGS[flags & 0x3f];
    }
    const transform = flags >> 6;
    let length: number;
    [length, offset] = readUIntBase128(woff2, offset);
    // glyf and loca are transformed at version 0; every other table at a nonzero version.
    const transformed = tag === 'glyf' || tag === 'loca' ? transform === 0 : transform !== 0;
    if (transformed) {
      [length, offset] = readUIntBase128(woff2, offset);
    }
    entries.push({ tag: tag, length: length });
  }
  const stream = brotliDecompressSync(woff2.subarray(offset, offset + compressedSize));
  const tables = new Map<string, Buffer>();
  let start = 0;
  for (const { tag, length } of entries) {
    tables.set(tag, stream.subarray(start, start + length));
    start += length;
  }
  return tables;
}

function table(tables: Map<string, Buffer>, tag: string): Buffer {
  const data = tables.get(tag);
  if (!data) {
    throw new Error(`woff2: no ${tag} table`);
  }
  return data;
}

/** The character of each glyph that the `cmap` maps a character to. */
function charactersOfGlyphs(cmap: Buffer): Map<number, string> {
  const characters = new Map<number, string>();
  const numSubtables = cmap.readUInt16BE(2);
  for (let i = 0; i < numSubtables; i++) {
    const subtable = cmap.readUInt32BE(4 + i * 8 + 4);
    const format = cmap.readUInt16BE(subtable);
    if (format === 4) {
      const segments = cmap.readUInt16BE(subtable + 6) / 2;
      const ends = subtable + 14;
      const starts = ends + segments * 2 + 2;
      const deltas = starts + segments * 2;
      const rangeOffsets = deltas + segments * 2;
      for (let s = 0; s < segments; s++) {
        const end = cmap.readUInt16BE(ends + s * 2);
        const delta = cmap.readUInt16BE(deltas + s * 2);
        const rangeOffset = cmap.readUInt16BE(rangeOffsets + s * 2);
        for (let code = cmap.readUInt16BE(starts + s * 2); code <= end && code !== 0xffff; code++) {
          let glyph: number;
          if (rangeOffset === 0) {
            glyph = (code + delta) & 0xffff;
          } else {
            const start = cmap.readUInt16BE(starts + s * 2);
            const at = rangeOffsets + s * 2 + rangeOffset + (code - start) * 2;
            const raw = cmap.readUInt16BE(at);
            glyph = raw === 0 ? 0 : (raw + delta) & 0xffff;
          }
          if (glyph !== 0 && !characters.has(glyph)) {
            characters.set(glyph, String.fromCodePoint(code));
          }
        }
      }
    } else if (format === 12) {
      const groups = cmap.readUInt32BE(subtable + 12);
      for (let g = 0; g < groups; g++) {
        const group = subtable + 16 + g * 12;
        const first = cmap.readUInt32BE(group);
        const last = cmap.readUInt32BE(group + 4);
        const firstGlyph = cmap.readUInt32BE(group + 8);
        for (let code = first; code <= last; code++) {
          const glyph = firstGlyph + code - first;
          if (!characters.has(glyph)) {
            characters.set(glyph, String.fromCodePoint(code));
          }
        }
      }
    }
  }
  return characters;
}

/** The glyphs of an OpenType coverage table, in coverage order. */
function coveredGlyphs(data: Buffer, coverage: number): number[] {
  const format = data.readUInt16BE(coverage);
  const count = data.readUInt16BE(coverage + 2);
  const glyphs: number[] = [];
  for (let i = 0; i < count; i++) {
    if (format === 1) {
      glyphs.push(data.readUInt16BE(coverage + 4 + i * 2));
    } else {
      const range = coverage + 4 + i * 6;
      for (let glyph = data.readUInt16BE(range); glyph <= data.readUInt16BE(range + 2); glyph++) {
        glyphs.push(glyph);
      }
    }
  }
  return glyphs;
}

/** The component glyphs of each ligature of a ligature substitution subtable. */
function ligatureComponents(gsub: Buffer, subtable: number): number[][] {
  const firstGlyphs = coveredGlyphs(gsub, subtable + gsub.readUInt16BE(subtable + 2));
  const ligatures: number[][] = [];
  firstGlyphs.forEach((first, index) => {
    const ligatureSet = subtable + gsub.readUInt16BE(subtable + 6 + index * 2);
    const count = gsub.readUInt16BE(ligatureSet);
    for (let i = 0; i < count; i++) {
      const ligature = ligatureSet + gsub.readUInt16BE(ligatureSet + 2 + i * 2);
      const components = gsub.readUInt16BE(ligature + 2);
      const rest = Array.from({ length: components - 1 }, (_, c) => gsub.readUInt16BE(ligature + 4 + c * 2));
      ligatures.push([first, ...rest]);
    }
  });
  return ligatures;
}

/**
 * Every letter sequence that the font substitutes one glyph for: for an
 * icon font, the icon names that an element can hold and have drawn.
 */
export function ligaturesIn(woff2: Buffer): Set<string> {
  const tables = woff2Tables(woff2);
  const characters = charactersOfGlyphs(table(tables, 'cmap'));
  const gsub = table(tables, 'GSUB');
  const lookupList = gsub.readUInt16BE(8);
  const names = new Set<string>();
  const lookupCount = gsub.readUInt16BE(lookupList);
  for (let l = 0; l < lookupCount; l++) {
    const lookup = lookupList + gsub.readUInt16BE(lookupList + 2 + l * 2);
    const type = gsub.readUInt16BE(lookup);
    const subtableCount = gsub.readUInt16BE(lookup + 4);
    for (let s = 0; s < subtableCount; s++) {
      let subtable = lookup + gsub.readUInt16BE(lookup + 6 + s * 2);
      let subtableType = type;
      if (type === EXTENSION_LOOKUP) {
        subtableType = gsub.readUInt16BE(subtable + 2);
        subtable += gsub.readUInt32BE(subtable + 4);
      }
      if (subtableType !== LIGATURE_LOOKUP) {
        continue;
      }
      for (const components of ligatureComponents(gsub, subtable)) {
        names.add(components.map((glyph) => characters.get(glyph) ?? '�').join(''));
      }
    }
  }
  return names;
}

/** The tags of the variation axes that the `fvar` table of the font declares. */
export function variationAxesOf(woff2: Buffer): Set<string> {
  const fvar = table(woff2Tables(woff2), 'fvar');
  const axesOffset = fvar.readUInt16BE(4);
  const axisCount = fvar.readUInt16BE(8);
  const axisSize = fvar.readUInt16BE(10);
  return new Set(Array.from({ length: axisCount }, (_, a) => readTag(fvar, axesOffset + a * axisSize)));
}

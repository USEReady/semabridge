/**
 * Genie's answer text as display pieces: bold and inline code only, everything
 * else literal. Deliberately conservative -- anything ambiguous or unsupported
 * stays exactly as Genie wrote it.
 *
 *   text  -> shown as is
 *   bold  -> `**x**` at word boundaries; the two `**` markers are the ONLY
 *            characters ever removed
 *   code  -> a single-backtick span on one line, shown in monospace WITH its
 *            backticks (they may be SQL identifier quotes: SELECT `order date`)
 *
 * Fenced blocks (a line starting, after optional spaces, with ```) are literal up
 * to and including the closing fence (or the end, if unclosed). Escaped markers
 * (\*, \`), runs of 3+ asterisks, double/triple backticks, unmatched delimiters,
 * bold across lines, italics, headings, lists, links, tables and HTML all stay
 * literal. Invariant: joining the pieces (bold wrapped back in **) gives the
 * original text.
 */

const FENCE = /^\s*```/;
const WORD = /[\p{L}\p{N}_]/u;

const isWord = (ch) => ch !== undefined && WORD.test(ch);
const isSpace = (ch) => ch !== undefined && /\s/.test(ch);
const escaped = (s, i) => i > 0 && s[i - 1] === '\\';

/** `**` at i: not escaped and not part of a longer run of asterisks. */
function isDouble(s, i) {
  return s[i] === '*' && s[i + 1] === '*' && s[i - 1] !== '*' && s[i + 2] !== '*' && !escaped(s, i);
}

/** Single-backtick code spans of one line: [[start, endExclusive], ...]. */
function codeRanges(line) {
  const out = [];
  let i = 0;
  while (i < line.length) {
    const single = line[i] === '`' && line[i - 1] !== '`' && line[i + 1] !== '`' && !escaped(line, i);
    if (!single) { i += 1; continue; }
    const j = line.indexOf('`', i + 1);
    const closes = j > i + 1 && line[j + 1] !== '`';
    if (closes) { out.push([i, j + 1]); i = j + 1; } else { i += 1; }
  }
  return out;
}

/** Bold spans inside line[from, to): [[open, closeEnd], ...] in line positions. */
function boldRanges(line, from, to) {
  const out = [];
  let p = from;
  while (p < to - 1) {
    const opens = isDouble(line, p) && !isWord(line[p - 1]) && p + 2 < to && !isSpace(line[p + 2]);
    if (!opens) { p += 1; continue; }
    let q = p + 2;
    let found = -1;
    while (q < to - 1) {
      if (isDouble(line, q) && q > p + 2 && !isSpace(line[q - 1]) && !isWord(line[q + 2])) { found = q; break; }
      q += 1;
    }
    if (found >= 0) { out.push([p, found + 2]); p = found + 2; } else { p += 1; }
  }
  return out;
}

function pushText(pieces, value) {
  if (!value) return;
  const last = pieces[pieces.length - 1];
  if (last && last.type === 'text') last.value += value;
  else pieces.push({ type: 'text', value });
}

function formatLine(pieces, line) {
  let pos = 0;
  const textUntil = (end) => {
    for (const [a, b] of boldRanges(line, pos, end)) {
      pushText(pieces, line.slice(pos, a));
      pieces.push({ type: 'bold', value: line.slice(a + 2, b - 2) });
      pos = b;
    }
    pushText(pieces, line.slice(pos, end));
    pos = end;
  };
  for (const [a, b] of codeRanges(line)) {
    textUntil(a);
    pieces.push({ type: 'code', value: line.slice(a, b) });
    pos = b;
  }
  textUntil(line.length);
}

/** [{type: 'text' | 'bold' | 'code', value}] for Genie's answer text. */
export function parseGenieText(text) {
  const src = typeof text === 'string' ? text : '';
  const pieces = [];
  if (!src) return pieces;
  let fenced = false;
  const lines = src.split('\n');
  lines.forEach((line, n) => {
    if (FENCE.test(line)) {
      pushText(pieces, line);
      fenced = !fenced;
    } else if (fenced) {
      pushText(pieces, line);
    } else {
      formatLine(pieces, line);
    }
    if (n < lines.length - 1) pushText(pieces, '\n');
  });
  return pieces;
}

/** The original text back from the pieces (used by tests for the invariant). */
export function joinGeniePieces(pieces) {
  return (pieces || []).map((p) => (p.type === 'bold' ? `**${p.value}**` : p.value)).join('');
}

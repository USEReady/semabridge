/**
 * Genie answer formatting: bold and inline code only, everything else literal.
 * Every case also checks the invariant: the pieces join back to the original.
 *
 * Run: node --test src/utils/genieText.test.js   (from frontend/)
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { joinGeniePieces, parseGenieText } from './genieText.js';

// compact view: text as is, bold as [b:x], code as [c:x]
const view = (s) => parseGenieText(s).map((p) => (p.type === 'text' ? p.value : `[${p.type[0]}:${p.value}]`)).join('');

function check(input, expected) {
  const pieces = parseGenieText(input);
  assert.equal(joinGeniePieces(pieces), input, `invariant broken for ${JSON.stringify(input)}`);
  assert.equal(view(input), expected, JSON.stringify(input));
}

const CASES = [
  // supported
  ['The total is **10,000**', 'The total is [b:10,000]'],
  ['- **cases_metrics:** case count **10000**', '- [b:cases_metrics:] case count [b:10000]'],
  ['(**bold**).', '([b:bold]).'],
  ['from `cases_metrics`', 'from [c:`cases_metrics`]'],
  // SQL identifier quotes keep their backticks
  ['SELECT `order date` FROM `sales`', 'SELECT [c:`order date`] FROM [c:`sales`]'],
  ['`SELECT * FROM t`', '[c:`SELECT * FROM t`]'],
  ['`a ** b`', '[c:`a ** b`]'],
  ['`**x**`', '[c:`**x**`]'],
  // literal: math, operators, single *
  ['2**3**4', '2**3**4'],
  ['a**b', 'a**b'],
  ['2 ** 3', '2 ** 3'],
  ['5 * 3', '5 * 3'],
  ['price*qty*2', 'price*qty*2'],
  // literal: unmatched, triple, quadruple, escaped
  ['**unclosed', '**unclosed'],
  ['closed**', 'closed**'],
  ['***x***', '***x***'],
  ['****', '****'],
  ['\\*\\*not bold\\*\\*', '\\*\\*not bold\\*\\*'],
  ['\\**x**', '\\**x**'],
  ['it`s', 'it`s'],
  ['a \\`b` c', 'a \\`b` c'],
  ['use ``x`` here', 'use ``x`` here'],
  ['inline ```sql``` text', 'inline ```sql``` text'],
  ['** spaced **', '** spaced **'],
  // ambiguous nesting stays literal around code
  ['**a `b` c**', '**a [c:`b`] c**'],
  // unsupported Markdown stays literal
  ['__x__ and _y_', '__x__ and _y_'],
  ['# Heading\n1. item\n[a](b)\na | b', '# Heading\n1. item\n[a](b)\na | b'],
  ['<b>x</b><script>', '<b>x</b><script>'],
  ['cases\\_metrics', 'cases\\_metrics'],
  // line handling
  ['**a\nb**', '**a\nb**'],
  ['line one **x**\n\n- **y**', 'line one [b:x]\n\n- [b:y]'],
  ['a **b**\r\nc', 'a [b:b]\r\nc'],
];

test('bold and code are formatted; everything else is literal', () => {
  for (const [input, expected] of CASES) check(input, expected);
});

test('fenced blocks are literal, including indented fences and unclosed fences', () => {
  check('```sql\nSELECT **x**, `a` FROM t\n```\nafter **y**',
    '```sql\nSELECT **x**, `a` FROM t\n```\nafter [b:y]');
  check('  ```\n**x**\n  ```\n**z**', '  ```\n**x**\n  ```\n[b:z]');
  check('before **a**\n```\n**b** never closed', 'before [b:a]\n```\n**b** never closed');
});

test('empty or missing text gives nothing', () => {
  assert.deepEqual(parseGenieText(''), []);
  assert.deepEqual(parseGenieText(undefined), []);
  assert.deepEqual(parseGenieText(null), []);
});

test('real Genie answers from live testing', () => {
  const caseCount = 'The total case count is **10,000** from `semabridge_dev.semantic_schema.cases_metrics`. '
    + 'This result comes from an **incomplete** view that is noted as not verified for business use.';
  check(caseCount, 'The total case count is [b:10,000] from [c:`semabridge_dev.semantic_schema.cases_metrics`]. '
    + 'This result comes from an [b:incomplete] view that is noted as not verified for business use.');

  const summary = 'This result is a **6-row sample** across six metric datasets.\n'
    + '- **accounts_metrics:** average annual revenue **71700000**, average employees **6039**\n'
    + '- **opportunities_metrics:** revenue won **29621000**, revenue open **6207700**';
  check(summary, 'This result is a [b:6-row sample] across six metric datasets.\n'
    + '- [b:accounts_metrics:] average annual revenue [b:71700000], average employees [b:6039]\n'
    + '- [b:opportunities_metrics:] revenue won [b:29621000], revenue open [b:6207700]');
});

test('only the bold markers are ever removed', () => {
  for (const [input] of CASES) {
    const shown = parseGenieText(input).map((p) => p.value).join('');
    const removed = input.length - shown.length;
    const bolds = parseGenieText(input).filter((p) => p.type === 'bold').length;
    assert.equal(removed, bolds * 4, JSON.stringify(input));
  }
});

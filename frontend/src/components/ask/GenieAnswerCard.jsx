import React, { useState } from 'react';
import { AlertTriangle, ArrowUp, ChevronDown, ChevronRight, Copy, Check, Loader2, RotateCcw } from 'lucide-react';
import AnswerResult from './AnswerResult';
import { BTN, CARD, CHIP, LINK_BTN } from './askStyles';
import { parseGenieText } from '../../utils/genieText';

const INLINE_CODE = {
  fontFamily: 'var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace)',
  fontSize: '0.92em',
  padding: '0 3px',
  borderRadius: 4,
  background: 'var(--bg-surface-raised)',
};

/** Genie's answer text: bold and inline code (backticks kept); everything else
 *  literal. Falls back to the plain text if formatting fails. */
function GenieText({ text }) {
  let pieces;
  try {
    pieces = parseGenieText(text);
  } catch {
    return text;
  }
  return pieces.map((p, i) => {
    if (p.type === 'bold') return <strong key={i}>{p.value}</strong>;
    if (p.type === 'code') return <code key={i} style={INLINE_CODE}>{p.value}</code>;
    return <React.Fragment key={i}>{p.value}</React.Fragment>;
  });
}

/**
 * One answer from a registered Ask AI platform (Databricks Genie). Genie runs
 * the query itself, so there is no Run, Certify or offline draft here: the
 * card shows Genie's text, its SQL (read-only) and its result, and lets the
 * user continue the same conversation.
 *
 * entry.status: loading | pending | completed | needs_choice | refused | error
 */

const STATUS_TEXT = {
  SUBMITTED: 'Question sent',
  FETCHING_METADATA: 'Reading the metric views',
  FILTERING_CONTEXT: 'Choosing the metric view',
  ASKING_AI: 'Writing the query',
  PENDING_WAREHOUSE: 'Waiting for the SQL warehouse',
  EXECUTING_QUERY: 'Running the query',
};

function SqlBlock({ sql, description }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(sql);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard unavailable */
    }
  };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <button type="button" onClick={() => setOpen((o) => !o)} style={{ ...LINK_BTN, display: 'inline-flex', alignItems: 'center', gap: 4, textDecoration: 'none', alignSelf: 'flex-start' }}>
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />} SQL written by Genie
      </button>
      {open && (
        <div style={{ position: 'relative' }}>
          {description && <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginBottom: 6 }}>{description}</div>}
          <pre style={{ margin: 0, padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)', fontSize: 11.5, lineHeight: 1.5, overflowX: 'auto', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
            {sql}
          </pre>
          <button type="button" onClick={copy} title="Copy SQL" style={{ ...BTN, position: 'absolute', top: 6, right: 6, padding: '3px 7px' }}>
            {copied ? <Check size={12} /> : <Copy size={12} />}
          </button>
        </div>
      )}
    </div>
  );
}

function FollowUp({ onSend, disabled }) {
  const [text, setText] = useState('');
  const send = () => {
    const q = text.trim();
    if (!q || disabled) return;
    onSend(q);
    setText('');
  };
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
      style={{ display: 'flex', gap: 8, alignItems: 'center', borderTop: '1px solid var(--border-main)', paddingTop: 12 }}
    >
      <input
        aria-label="Ask a follow-up"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Ask a follow-up…"
        disabled={disabled}
        style={{ flex: 1, padding: '7px 10px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-input)', color: 'var(--text-primary)', fontSize: 12.5 }}
      />
      <button type="submit" disabled={disabled || !text.trim()} style={{ ...BTN, opacity: disabled || !text.trim() ? 0.55 : 1 }}>
        <ArrowUp size={13} /> Ask
      </button>
    </form>
  );
}

export default function GenieAnswerCard({ entry, canFollowUp, busy, onFollowUp, onPickModel, onRetry }) {
  const a = entry.answer || {};
  const model = a.model?.display_name || a.model?.model_key;
  const status = entry.status;

  return (
    <div style={CARD}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
        <span style={CHIP}>Databricks Genie</span>
        {model && <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>Answered from: <strong>{model}</strong></span>}
      </div>

      {(status === 'loading' || status === 'pending') && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--text-secondary)' }}>
          <Loader2 size={15} className="spin" style={{ animation: 'spin 1s linear infinite' }} />
          Genie is working… {STATUS_TEXT[a.platform_status] ? `(${STATUS_TEXT[a.platform_status]})` : ''}
        </div>
      )}

      {status === 'completed' && (
        <>
          {a.text && <div style={{ fontSize: 13.5, lineHeight: 1.55, whiteSpace: 'pre-wrap' }}><GenieText text={a.text} /></div>}
          {a.note && <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>{a.note}</div>}
          {a.result && (
            <>
              <AnswerResult columns={a.result.columns} rows={a.result.rows} />
              {a.result.truncated && (
                <div style={{ fontSize: 11.5, color: 'var(--text-tertiary)' }}>
                  Showing the first {a.result.rows.length} rows{a.result.row_count ? ` of ${a.result.row_count}` : ''}.
                </div>
              )}
            </>
          )}
          {!a.text && !a.result && !a.sql && (
            <div style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>Genie returned no answer for this question.</div>
          )}
          {a.sql && <SqlBlock sql={a.sql} description={a.sql_description} />}
        </>
      )}

      {status === 'needs_choice' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>{a.message}</div>
          {a.options?.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              <span style={{ fontSize: 12, color: 'var(--text-tertiary)', alignSelf: 'center' }}>Which model?</span>
              {a.options.map((o) => (
                <button key={o.model_key || '_'} type="button" style={BTN} disabled={busy} onClick={() => onPickModel(o.model_key)}>
                  {o.display_name || o.model_key || 'Model'}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {(status === 'refused' || status === 'error') && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13, color: 'var(--text-secondary)' }}>
            <AlertTriangle size={15} color="var(--accent-amber, #d97706)" style={{ flexShrink: 0, marginTop: 2 }} />
            <span>{entry.error || a.message || 'Genie could not answer this question.'}</span>
          </div>
          {onRetry && (
            <button type="button" style={{ ...BTN, alignSelf: 'flex-start' }} disabled={busy} onClick={onRetry}>
              <RotateCcw size={12} /> Ask again
            </button>
          )}
        </div>
      )}

      {canFollowUp && status === 'completed' && <FollowUp onSend={onFollowUp} disabled={busy} />}
    </div>
  );
}

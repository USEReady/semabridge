import { readableDryRunError } from '../../utils/dryRunErrors';

/** A dry-run failure as a readable sentence, with the raw text behind "Show details". */
export default function ReadableDryRunError({ error, fallback = '' }) {
  const { message, detail } = readableDryRunError(error);
  if (!message) return <>{fallback}</>;
  return (
    <span>
      {message}
      {detail && (
        <details style={{ marginTop: 4 }}>
          <summary style={{ cursor: 'pointer', fontSize: 11, opacity: 0.85 }}>Show details</summary>
          <code style={{ display: 'block', fontSize: 11, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', marginTop: 4 }}>{detail}</code>
        </details>
      )}
    </span>
  );
}

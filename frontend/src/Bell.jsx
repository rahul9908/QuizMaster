import { useEffect, useRef, useState } from 'react';
import { api, errorText, getEditKey, ownedQuizKeys } from './api.js';
import { CopyLink } from './Library.jsx';
import Ico from './icons.jsx';

const SEEN_KEY = 'qm_notif_seen';
const seenId = () => Number(localStorage.getItem(SEEN_KEY)) || 0;

function text(n) {
  const t = `"${n.quiz_title}"`;
  const d = n.data || {};
  switch (n.type) {
    case 'retry_requested': return `${d.username || n.username} asked you to retry ${t}.`;
    case 'attempt_finished': return `${d.display_name || d.username} finished ${t}: ${d.correct} / ${d.total}.`;
    case 'quiz_ready': return `${t} is ready.`;
    case 'quiz_failed': return `${t} failed (${d.failure_code || 'unknown'})${d.retryable ? '' : '; retrying will not help'}.`;
    default: return `${t}: ${n.type}`;
  }
}

// Owner notifications. Polls every 15 s; the server only answers for quizzes whose edit key we send.
export default function Bell({ viewKey, onEdit, onBoard }) {
  const [items, setItems] = useState([]);
  const [owns, setOwns] = useState(ownedQuizKeys().length > 0);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState(seenId);
  const [retry, setRetry] = useState({}); // quiz_id -> 'busy' | 'done' | error
  const box = useRef(null);
  const btn = useRef(null);

  useEffect(() => {
    let stop = false;
    async function poll() {
      const quizzes = ownedQuizKeys();
      setOwns(quizzes.length > 0);
      if (!quizzes.length) return;
      try {
        const d = await api('/notifications/query', { method: 'POST', body: { quizzes, since_id: null } });
        if (!stop) { setItems(d.notifications); setErr(null); }
      } catch (e) {
        if (!stop) setErr(e);
      }
    }
    poll();
    // 30 s, and only while the tab is visible, so several tabs on one IP stay well under the rate limit.
    const t = setInterval(() => { if (!document.hidden) poll(); }, 30000);
    const onVis = () => { if (!document.hidden) poll(); };
    document.addEventListener('visibilitychange', onVis);
    return () => { stop = true; clearInterval(t); document.removeEventListener('visibilitychange', onVis); };
  }, [viewKey]);

  // Panel open = everything currently listed counts as seen.
  useEffect(() => {
    if (!open) return;
    const max = Math.max(seen, ...items.map((n) => n.id));
    if (max > seen) { localStorage.setItem(SEEN_KEY, String(max)); setSeen(max); }
  }, [open, items, seen]);

  useEffect(() => {
    if (!open) return;
    const click = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const key = (e) => { if (e.key === 'Escape') { setOpen(false); btn.current?.focus(); } };
    document.addEventListener('mousedown', click);
    document.addEventListener('keydown', key);
    return () => { document.removeEventListener('mousedown', click); document.removeEventListener('keydown', key); };
  }, [open]);

  async function doRetry(id) {
    setRetry((r) => ({ ...r, [id]: 'busy' }));
    try {
      await api(`/quizzes/${id}/retry`, { method: 'POST', editKey: getEditKey(id) });
      setRetry((r) => ({ ...r, [id]: 'done' }));
    } catch (e) {
      setRetry((r) => ({ ...r, [id]: e }));
    }
  }

  if (!owns) return null;
  const unread = items.filter((n) => n.id > seen).length;
  return (
    <span className="bell" ref={box}>
      <button type="button" ref={btn} aria-expanded={open} aria-haspopup="true" onClick={() => setOpen(!open)}>
        <Ico n="bell" />Notifications{unread > 0 && <span className="badge" aria-label={`${unread} unread`}> {unread}</span>}
      </button>
      {open && (
        <div className="panel" role="region" aria-label="Notifications">
          {err && <p className="error" role="alert">{errorText(err)}</p>}
          {items.length === 0 && !err && <p>No notifications yet. They appear when someone plays or asks you to retry a quiz you uploaded.</p>}
          <ul>
            {items.map((n) => {
              const r = retry[n.quiz_id];
              const canRetry = n.type === 'retry_requested' || (n.type === 'quiz_failed' && n.data?.retryable);
              return (
                <li key={n.id}>
                  <p>{text(n)}</p>
                  <small>{new Date(n.created_at).toLocaleString()}</small>
                  <p>
                    {canRetry && r !== 'done' && (
                      <button type="button" onClick={() => doRetry(n.quiz_id)} disabled={r === 'busy'}>{r === 'busy' ? 'Retrying...' : 'Retry'}</button>
                    )}
                    {canRetry && r === 'done' && <span role="status">Processing: retry started.</span>}
                    {canRetry && r && r !== 'busy' && r !== 'done' && <span className="error" role="alert">{errorText(r)}</span>}
                    {n.type === 'quiz_ready' && (
                      <>
                        <CopyShare id={n.quiz_id} />{' '}
                        <button type="button" onClick={() => { setOpen(false); onEdit(n.quiz_id); }}>Edit quiz</button>
                      </>
                    )}
                    {n.type === 'attempt_finished' && (
                      <a href={`/leaderboard?quiz=${encodeURIComponent(n.quiz_id)}`}
                        onClick={(e) => { e.preventDefault(); setOpen(false); onBoard(n.quiz_id); }}>Leaderboard</a>
                    )}
                  </p>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </span>
  );
}

const CopyShare = ({ id }) => <CopyLink id={id} label="Copy share link" />;

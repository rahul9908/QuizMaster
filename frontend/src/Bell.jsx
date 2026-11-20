import { useEffect, useRef, useState } from 'react';
import { api, errorText, getEditKey, ownedQuizKeys } from './api.js';
import { CopyLink } from './Library.jsx';
import Ico from './icons.jsx';
import { Btn } from './ui.jsx';

const SEEN_KEY = 'qm_notif_seen'; // watermark set by "Mark all read"
const READ_KEY = 'qm_notif_read'; // individual ids read by acting on a row
const seenId = () => Number(localStorage.getItem(SEEN_KEY)) || 0;
const readIds = () => { try { return new Set(JSON.parse(localStorage.getItem(READ_KEY)) || []); } catch { return new Set(); } };


function ago(iso) {
  const s = Math.max(0, (Date.now() - new Date(iso)) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

function dayLabel(iso) {
  const d = new Date(iso); const t = new Date();
  const days = Math.round((new Date(t.getFullYear(), t.getMonth(), t.getDate()) - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  return days === 0 ? 'Today' : days === 1 ? 'Yesterday' : d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
}

// items are newest first. Drop identical rows, merge runs of the same burst type on one quiz, bucket by day.
function build(items) {
  const seenKeys = new Set();
  const rows = [];
  for (const n of items) {
    const k = [n.type, n.quiz_id, JSON.stringify(n.data || {}), n.username].join('|');
    if (seenKeys.has(k)) continue;
    seenKeys.add(k);
    const last = rows[rows.length - 1];
    const burst = n.type === 'attempt_finished' || n.type === 'retry_requested';
    if (burst && last && last.type === n.type && last.quiz_id === n.quiz_id && dayLabel(last.created_at) === dayLabel(n.created_at)) last.items.push(n);
    else rows.push({ type: n.type, quiz_id: n.quiz_id, quiz_title: n.quiz_title, created_at: n.created_at, items: [n] });
  }
  const days = [];
  for (const r of rows) {
    const label = dayLabel(r.created_at);
    if (!days.length || days[days.length - 1].label !== label) days.push({ label, rows: [] });
    days[days.length - 1].rows.push(r);
  }
  return days;
}

const FAIL = {
  ai_unavailable: 'AI unavailable', too_few_questions: 'too few good questions', interrupted: 'interrupted',
  internal_error: 'server error', budget_exhausted: 'AI budget used up', scanned: 'scanned PDF (no text)',
  encrypted: 'password-protected PDF', corrupt: 'file is damaged', empty: 'no readable text', too_many_pages: 'too many pages',
};
const who = (n) => n.data?.display_name || n.data?.username || n.username;
function text(r) {
  const t = `"${r.quiz_title}"`;
  const n = r.items[0]; const d = n.data || {}; const c = r.items.length;
  switch (r.type) {
    case 'retry_requested': return c > 1 ? `${c} people asked you to retry ${t}` : `${who(n)} asked you to retry ${t}`;
    case 'attempt_finished': return c > 1 ? `${c} players finished ${t}` : `${who(n)} finished ${t}: ${d.correct} / ${d.total}`;
    case 'quiz_ready': return `${t} is ready`;
    case 'quiz_failed': return `${t} failed: ${FAIL[d.failure_code] || 'something went wrong'}${d.retryable ? '' : ' (retrying won’t help)'}`;
    default: return `${t}: ${r.type}`;
  }
}

// Owner notifications. Polls every 30 s; the server only answers for quizzes whose edit key we send.
export default function Bell({ viewKey, onEdit, onBoard }) {
  const [items, setItems] = useState([]);
  const [owns, setOwns] = useState(ownedQuizKeys().length > 0);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState(seenId);
  const [read, setRead] = useState(readIds);
  const [openRows, setOpenRows] = useState({});
  const [retry, setRetry] = useState({}); // quiz_id -> 'busy' | 'done' | error
  const box = useRef(null);
  const btn = useRef(null);
  const panel = useRef(null);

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

  useEffect(() => { if (open) panel.current?.focus(); }, [open]);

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
  const isUnread = (n) => n.id > seen && !read.has(n.id);
  const unread = items.filter(isUnread).length;
  const markAll = () => {
    const max = Math.max(seen, ...items.map((n) => n.id));
    localStorage.setItem(SEEN_KEY, String(max)); setSeen(max);
  };
  const markRow = (r) => {
    const next = new Set([...read, ...r.items.map((n) => n.id)]);
    localStorage.setItem(READ_KEY, JSON.stringify([...next].slice(-500))); setRead(next);
  };
  const days = build(items);
  return (
    <span className="bell" ref={box}>
      <button type="button" ref={btn} aria-expanded={open} aria-haspopup="true" onClick={() => setOpen(!open)}>
        <Ico n="bell" />Notifications{unread > 0 && <span className="badge" aria-label={`${unread} unread`}> {unread > 99 ? '99+' : unread}</span>}
      </button>
      {open && (
        <div className="panel" role="region" aria-label="Notifications" tabIndex={-1} ref={panel}>
          <div className="phead">
            <div className="ptop">
              <strong>Notifications</strong>
              {unread > 0 && <span className="count">{unread > 99 ? '99+' : unread} new</span>}
              <button type="button" className="mark" onClick={markAll} disabled={unread === 0}>Mark all read</button>
            </div>
          </div>
          <div className="pbody">
            {err && <p className="error" role="alert">{errorText(err)}</p>}
            {days.length === 0 && !err && (
              <p className="empty">You're all caught up.</p>
            )}
            {days.map((day) => (
              <section key={day.label}>
                <h3 className="day">{day.label}</h3>
                <ul>
                  {day.rows.map((r) => {
                    const rk = r.type + r.items[0].id;
                    const rt = retry[r.quiz_id];
                    const un = r.items.some(isUnread);
                    const canRetry = r.type === 'retry_requested' || (r.type === 'quiz_failed' && r.items[0].data?.retryable);
                    return (
                      <li key={rk} className={un ? 'unread' : ''} tabIndex={0}>
                        <span className="dot" role="img" aria-label={un ? 'unread' : undefined} aria-hidden={un ? undefined : true} />
                        <div className="nbody">
                        <p className="line">{text(r)}</p>
                        <p className="time">{ago(r.created_at)}</p>
                        {r.type === 'attempt_finished' && r.items.length > 1 && (
                          <>
                            <button type="button" className="link" aria-expanded={!!openRows[rk]}
                              onClick={() => setOpenRows({ ...openRows, [rk]: !openRows[rk] })}>
                              {openRows[rk] ? 'Hide' : 'Show'} players
                            </button>
                            {openRows[rk] && (
                              <ul className="sub">
                                {r.items.map((n) => <li key={n.id}>{who(n)}: {n.data?.correct} / {n.data?.total}</li>)}
                              </ul>
                            )}
                          </>
                        )}
                        <p className="acts">
                          {canRetry && rt !== 'done' && (
                            <Btn icon="retry" onClick={() => { markRow(r); doRetry(r.quiz_id); }} disabled={rt === 'busy'}>{rt === 'busy' ? 'Retrying...' : 'Retry'}</Btn>
                          )}
                          {canRetry && rt === 'done' && <span role="status">Processing: retry started.</span>}
                          {canRetry && rt && rt !== 'busy' && rt !== 'done' && <span className="error" role="alert">{errorText(rt)}</span>}
                          {r.type === 'quiz_ready' && (
                            <>
                              <span onClick={() => markRow(r)}><CopyShare id={r.quiz_id} /></span>
                              <Btn icon="edit" onClick={() => { markRow(r); setOpen(false); onEdit(r.quiz_id); }}>Edit</Btn>
                            </>
                          )}
                          {r.type === 'attempt_finished' && (
                            <a href={`/leaderboard?quiz=${encodeURIComponent(r.quiz_id)}`}
                              onClick={(e) => { e.preventDefault(); markRow(r); setOpen(false); onBoard(r.quiz_id); }}>Leaderboard</a>
                          )}
                        </p>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ))}
          </div>
        </div>
      )}
    </span>
  );
}

const CopyShare = ({ id }) => <CopyLink id={id} label="Share" />;

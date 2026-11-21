import { useEffect, useRef, useState } from 'react';
import { api } from './api.js';
import Ico from './icons.jsx';

// Header profile control: the avatar opens a small menu with the player's figures, a link to their
// history and Sign out (signing out never happens on a single click).
export default function ProfileMenu({ user, onHistory, onSignOut }) {
  const [open, setOpen] = useState(false);
  const [stats, setStats] = useState(null);
  const box = useRef(null);
  const btn = useRef(null);

  useEffect(() => {
    if (!open) return;
    let alive = true;
    Promise.all([api('/players/' + encodeURIComponent(user)), api('/leaderboard?limit=100')])
      .then(([p, board]) => {
        if (!alive) return;
        const row = board.entries.find((e) => e.username === user);
        setStats({ correct: p.total_correct, played: p.quizzes_played, attempts: p.attempts.length, rank: row?.rank, of: board.entries.length });
      })
      .catch(() => alive && setStats(null));
    const click = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const key = (e) => { if (e.key === 'Escape') { setOpen(false); btn.current?.focus(); } };
    document.addEventListener('mousedown', click);
    document.addEventListener('keydown', key);
    return () => { alive = false; document.removeEventListener('mousedown', click); document.removeEventListener('keydown', key); };
  }, [open, user]);

  const initial = (user || '?').charAt(0).toUpperCase();
  return (
    <div className="profile" ref={box}>
      <button type="button" ref={btn} className="profile-btn" aria-haspopup="menu" aria-expanded={open}
        aria-label={`Account: ${user}`} onClick={() => setOpen(!open)}>
        <span className="avatar" aria-hidden="true">{initial}</span>
        <span className="profile-name">{user}</span>
        <Ico n="next" size={14} />
      </button>
      {open && (
        <div className="profile-menu" role="menu">
          <div className="profile-head">
            <span className="avatar lg" aria-hidden="true">{initial}</span>
            <div>
              <strong>{user}</strong>
              <small>Player</small>
            </div>
          </div>
          <dl className="profile-stats">
            <div><dt>Correct</dt><dd>{stats ? stats.correct : '–'}</dd></div>
            <div><dt>Quizzes</dt><dd>{stats ? stats.played : '–'}</dd></div>
            <div><dt>Rank</dt><dd>{stats ? (stats.rank ? `#${stats.rank}` : '–') : '–'}</dd></div>
          </dl>
          <button type="button" role="menuitem" className="ghost" onClick={() => { setOpen(false); onHistory(); }}>
            <Ico n="history" />My history
          </button>
          <button type="button" role="menuitem" className="ghost signout" onClick={() => { setOpen(false); onSignOut(); }}>
            <Ico n="user" />Sign out
          </button>
        </div>
      )}
    </div>
  );
}

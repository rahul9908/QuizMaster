import { useCallback, useEffect, useRef, useState } from 'react';
import { api, getToken } from './api.js';
import Ico from './icons.jsx';

const BASE = import.meta.env.VITE_API_BASE || '/api';

// ---------------------------------------------------------------- voice

// Free stand-in voice: the browser's own speech engine (no key, no cost, no extra service for
// the app). Used while the xAI voice is off (no XAI_API_KEY, or XAI_BUDGET_USD=0) and when xAI
// fails mid-quiz. Once /api/health reports voice_available, xAI takes over with no code change.
const synth = window.speechSynthesis || null;
synth?.getVoices(); // Chrome loads its voice list lazily; start now so it's ready for the first line

// Per quizmaster, the first listed voice the browser has wins (its "Natural" version when there
// is one), else any English voice. The names cover Edge's natural voices, Chrome's Google voices
// and the stock Windows and macOS voices.
const BROWSER = {
  archivist: { pitch: 0.95, rate: 0.92, names: ['Sonia', 'Libby', 'Aria', 'Jenny', 'UK English Female', 'Moira', 'Samantha', 'Zira'] },
  quizbeard: { pitch: 0.85, rate: 1.05, names: ['Ryan', 'Thomas', 'Guy', 'UK English Male', 'Daniel', 'David'] },
  deadpan: { pitch: 0.9, rate: 0.9, names: ['Christopher', 'Andrew', 'Eric', 'Mark', 'Fred', 'Alex'] },
};

// What the voice should say: "(page 4)" -> "on page 4", "Q2" -> "question 2", "lines 3-5" -> "lines 3 to 5", and
// brackets, quote marks and symbols dropped so they are not read out. The text on screen is unchanged.
export function speakable(text) {
  return String(text || '')
    .replace(/\((pages?|lines?)\s+([^)]*)\)/gi, ' on $1 $2')
    .replace(/\b(\d+)\s*[-\u2013]\s*\1\b/g, '$1')
    .replace(/\b(\d+)\s*[-\u2013]\s*(\d+)\b/g, '$1 to $2')
    .replace(/\bQ(\d+)\b/g, 'question $1')
    .replace(/[()[\]{}"\u201c\u201d\u2018\u2019*#_|<>+=~^`\\/]/g, ' ')
    .replace(/\s+([,.;:!?])/g, '$1')
    .replace(/\s+/g, ' ')
    .trim();
}

function browserVoice(names) {
  const en = synth.getVoices().filter((v) => /^en/i.test(v.lang));
  for (const n of names) {
    const hits = en.filter((v) => new RegExp(`\\b${n}\\b`).test(v.name));
    if (hits.length) return hits.find((v) => /natural/i.test(v.name)) || hits[0];
  }
  return en[0] || null;
}

// Speaks quizmaster lines and moves the character's mouth while it talks: the xAI voice through
// POST /api/attempts/{id}/speech (needs the attempt's token; cached server-side, budget-guarded)
// when the backend has it, otherwise the browser voice above. Muted, or no speech support at all,
// means silence; text and animation never depend on the voice.
export function useVoice(attemptId, persona) {
  const [muted, setMuted] = useState(() => { try { return localStorage.getItem('qm_voice_muted') === '1'; } catch { return false; } });
  const [mode, setMode] = useState(null); // 'xai' | 'browser' | null; known once /health answers
  const [level, setLevel] = useState(0); // 0..1 mouth opening
  const [speaking, setSpeaking] = useState(false);
  const urls = useRef(new Map());
  const cur = useRef(null); // the Audio element or utterance playing now
  const fin = useRef(null); // resolves the Promise of the line playing now
  const seq = useRef(0); // bumped by every speak and stop, so a reply that arrives late is dropped
  const xaiDown = useRef(false);
  const ctx = useRef(null);
  const raf = useRef(0);
  const mutedRef = useRef(muted);
  mutedRef.current = muted;

  useEffect(() => {
    const fallback = synth ? 'browser' : null;
    api('/health').then((h) => setMode(h.voice_available ? 'xai' : fallback)).catch(() => setMode(fallback));
    return () => { stop(); urls.current.forEach((u) => URL.revokeObjectURL(u)); };
  }, []);

  const stop = useCallback(() => {
    seq.current++;
    cancelAnimationFrame(raf.current);
    const f = fin.current;
    fin.current = null;
    f?.();
    const c = cur.current;
    cur.current = null;
    if (c instanceof HTMLMediaElement) c.pause();
    else if (c) synth.cancel();
    setLevel(0);
    setSpeaking(false);
  }, []);

  // Browser voice: its audio can't be measured, so the mouth moves at a syllable-like rhythm.
  function sayInBrowser(text, mood) {
    const s = BROWSER[persona] || BROWSER.deadpan;
    const u = new SpeechSynthesisUtterance(speakable(text));
    u.voice = browserVoice(s.names);
    u.lang = u.voice?.lang || 'en-US';
    u.pitch = s.pitch + (mood === 'happy' ? 0.1 : mood === 'sad' ? -0.08 : 0);
    u.rate = s.rate + (mood === 'happy' ? 0.05 : mood === 'sad' ? -0.06 : 0);
    const end = () => { if (cur.current === u) stop(); };
    u.onend = end;
    u.onerror = end;
    u.onstart = () => {
      if (cur.current !== u) return;
      const t0 = performance.now();
      const tick = (now) => {
        const t = (now - t0) / 1000;
        setLevel(0.12 + 0.5 * Math.abs(Math.sin(t * Math.PI * 4.2)) * (0.75 + 0.25 * Math.sin(t * 2.1)));
        raf.current = requestAnimationFrame(tick);
      };
      raf.current = requestAnimationFrame(tick);
    };
    cur.current = u;
    setSpeaking(true);
    synth.speak(u);
  }

  const speak = useCallback(async (text, mood = 'neutral', opts = {}) => {
    if (!text || !attemptId || !persona || !mode || mutedRef.current) return;
    stop();
    const my = seq.current;
    let done;
    const played = new Promise((res) => { done = res; });
    fin.current = done; // resolved by stop(): the line ended, was replaced, or was interrupted
    const key = opts.replyId ? `r:${opts.replyId}` : text; // chat replies are spoken by id
    if (mode === 'xai' && !xaiDown.current && !opts.local) { // local: a line the server would refuse, browser voice only
      let url = urls.current.get(key);
      if (!url) {
        try { // the server picks the tone; `mood` only shapes the browser voice below
          const res = await fetch(`${BASE}/attempts/${encodeURIComponent(attemptId)}/speech`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Attempt-Token': getToken(attemptId) || '' },
            body: JSON.stringify(opts.replyId ? { reply_id: opts.replyId } : { text }),
            signal: AbortSignal.timeout(8000),
          });
          if (res.status === 200) {
            url = URL.createObjectURL(await res.blob());
            urls.current.set(key, url);
          }
        } catch {
          /* timeout or offline */
        }
      }
      if (my !== seq.current || mutedRef.current) return; // stopped, muted or replaced meanwhile
      if (url) { playAudio(url); return played; }
      // 204 (no key, budget used, provider down), error or timeout: browser voice from now on. A chat reply
      // refused by XAI_CHAT_VOICE=0 only falls back for itself; the quizmaster's own lines stay on xAI.
      if (!opts.replyId) xaiDown.current = true;
    }
    if (synth) { sayInBrowser(text, mood); return played; }
    fin.current = null;
  }, [attemptId, persona, mode, stop]);

  // xAI audio: the mouth follows its measured loudness.
  function playAudio(url) {
    const el = new Audio(url);
    cur.current = el;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        ctx.current = ctx.current || new AC();
        if (ctx.current.state === 'suspended') ctx.current.resume();
        const src = ctx.current.createMediaElementSource(el);
        const an = ctx.current.createAnalyser();
        an.fftSize = 512;
        src.connect(an);
        an.connect(ctx.current.destination);
        const buf = new Uint8Array(an.fftSize);
        let smooth = 0;
        const tick = () => {
          an.getByteTimeDomainData(buf);
          let sum = 0;
          for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
          const rms = Math.sqrt(sum / buf.length);
          smooth = smooth * 0.55 + Math.min(1, rms * 4.5) * 0.45;
          setLevel(smooth < 0.04 ? 0 : smooth);
          raf.current = requestAnimationFrame(tick);
        };
        tick();
      }
    } catch {
      /* no analyser: the audio still plays */
    }
    const end = () => { if (cur.current === el) stop(); };
    el.onended = end;
    el.onerror = end;
    setSpeaking(true);
    el.play().catch(end);
  }

  function toggleMute() {
    const next = !muted;
    setMuted(next);
    try { localStorage.setItem('qm_voice_muted', next ? '1' : '0'); } catch { /* ignore */ }
    if (next) stop();
  }

  return { speak, stop, level, speaking, muted, toggleMute, available: !!mode };
}

export function VoiceToggle({ voice }) {
  if (!voice.available) return null;
  return (
    <button type="button" className="ghost voice-toggle" onClick={voice.toggleMute}
      aria-pressed={!voice.muted} aria-label={voice.muted ? 'Turn quizmaster voice on' : 'Mute quizmaster voice'}
      title={voice.muted ? 'Voice off' : 'Voice on'}>
      <Ico n={voice.muted ? 'mute' : 'sound'} />
    </button>
  );
}

// ---------------------------------------------------------------- character

// Expression per mood. curve: mouth smile (+) / frown (-); open: resting mouth opening;
// brow: [left, right] raise in px (+ = up); tilt: inner-brow angle (+ = worried, - = stern);
// eyes: open | smile | wide | half; look: pupil offset [x, y].
const MOODS = {
  idle: { curve: 5, open: 0, brow: [0, 0], tilt: 0, eyes: 'open', look: [0, 0] },
  thinking: { curve: 0, open: 0, brow: [4, -1], tilt: 0, eyes: 'open', look: [3, -3] },
  happy: { curve: 12, open: 3, brow: [3, 3], tilt: 0, eyes: 'smile', look: [0, 0] },
  excited: { curve: 13, open: 9, brow: [5, 5], tilt: 0, eyes: 'wide', look: [0, 0] },
  sad: { curve: -7, open: 0, brow: [2, 2], tilt: 6, eyes: 'open', look: [0, 3] },
  proud: { curve: 10, open: 1, brow: [2, 2], tilt: 0, eyes: 'smile', look: [0, 0] },
  disappointed: { curve: -5, open: 0, brow: [-1, -1], tilt: -5, eyes: 'half', look: [0, 2] },
};

const LOOKS = {
  archivist: { skin: '#F2CDAE', cheek: '#E99A8F', shirt: '#7B2D3B', collar: '#F6EFE6', name: 'The Archivist' },
  quizbeard: { skin: '#E7B48C', cheek: '#E08C78', shirt: '#9C2F2F', collar: '#E9D7B5', name: 'Captain Quizbeard' },
  deadpan: { skin: '#F4D6BC', cheek: '#E7A595', shirt: '#5F5E52', collar: '#FFFFFF', name: 'Professor Deadpan' },
};

function mouthPath(cx, y, w, curve, open) {
  const up = y + curve * 0.55;
  const low = up + 2 + open * 2.2 + Math.max(curve, 0) * 0.45;
  return `M${cx - w},${y} Q${cx},${up} ${cx + w},${y} Q${cx},${low} ${cx - w},${y} Z`;
}

function Eye({ x, y, kind, look, lid, patch }) {
  if (patch) {
    return (
      <g>
        <ellipse cx={x} cy={y} rx="11" ry="10" fill="#1E2227" />
        {/* strap: up under the hat brim, and across to the ear, clear of the good eye */}
        <path d={`M${x - 4},${y - 9} L${x - 14},${y - 30} M${x + 10},${y - 2} L${x + 28},${y + 3}`} stroke="#1E2227" strokeWidth="3" strokeLinecap="round" />
      </g>
    );
  }
  if (kind === 'smile') {
    return <path d={`M${x - 8},${y + 2} Q${x},${y - 7} ${x + 8},${y + 2}`} fill="none" stroke="#23262B" strokeWidth="3.2" strokeLinecap="round" />;
  }
  const r = kind === 'wide' ? 11 : 9;
  const half = kind === 'half' ? 0.55 : lid;
  return (
    <g>
      <ellipse cx={x} cy={y} rx={r - 1} ry={r} fill="#fff" />
      <circle cx={x + look[0]} cy={y + look[1]} r={kind === 'wide' ? 5.2 : 4.6} fill="#23262B" />
      <circle cx={x + look[0] + 1.6} cy={y + look[1] - 1.8} r="1.4" fill="#fff" />
      {half > 0 && <rect className="lid-rest" x={x - r} y={y - r - 1} width={r * 2} height={(r * 2 + 2) * half} rx="3" fill="var(--qm-skin)" />}
      <rect className="lid-blink" x={x - r} y={y - r - 1} width={r * 2} height={r * 2 + 2} rx="4" fill="var(--qm-skin)" />
    </g>
  );
}

function Brow({ x, y, raise, tilt, side, color = '#4A3B30', thick = 3.5 }) {
  // side -1 = left brow, 1 = right brow; positive tilt lifts the inner end (worried).
  const inner = x - side * 9;
  const outer = x + side * 9;
  const yi = y - raise - tilt * 0.6;
  const yo = y - raise + tilt * 0.3;
  return <path d={`M${outer},${yo} Q${x},${Math.min(yi, yo) - 2} ${inner},${yi}`} fill="none" stroke={color} strokeWidth={thick} strokeLinecap="round" />;
}

// Original illustrated quizmasters with animated expressions. Purely decorative (aria-hidden);
// the spoken/written line next to it carries the meaning.
export function Character({ persona = 'deadpan', mood = 'idle', level = 0, size = 150 }) {
  const look = LOOKS[persona] || LOOKS.deadpan;
  const m = MOODS[mood] || MOODS.idle;
  const deadpan = persona === 'deadpan';
  // Professor Deadpan keeps a straighter face and heavier lids, except when genuinely impressed.
  const curve = deadpan && mood !== 'excited' ? m.curve * 0.45 : m.curve;
  const restLid = deadpan && !['excited', 'happy', 'proud'].includes(mood) ? 0.32 : 0;
  const open = Math.max(m.open, level * 15);
  const pirate = persona === 'quizbeard';
  const browColor = persona === 'archivist' ? '#B9B4AE' : persona === 'quizbeard' ? '#5A3418' : '#2A2A2A';

  return (
    <svg className={`qm-char m-${mood}${level > 0.05 ? ' talking' : ''}`} viewBox="0 0 200 200" width={size} height={size}
      aria-hidden="true" focusable="false" style={{ '--qm-skin': look.skin }}>
      <ellipse cx="100" cy="192" rx="54" ry="6" fill="rgba(23,26,32,0.10)" className="qm-shadow" />
      <g className="qm-body">
        {/* shoulders and outfit */}
        <path d="M38,200 Q40,152 100,148 Q160,152 162,200 Z" fill={look.shirt} />
        <path d="M84,150 L100,170 L116,150 Z" fill={look.collar} />
        {deadpan && <path d="M91,163 L100,168 L91,173 Z M109,163 L100,168 L109,173 Z" fill="#23365E" />}
        {persona === 'archivist' && <path d="M70,156 Q100,176 130,156 L128,166 Q100,186 72,166 Z" fill="#C79A3B" opacity="0.9" />}
        {pirate && <path d="M70,160 L80,200 M130,160 L120,200" stroke="#E2C27A" strokeWidth="4" />}
        <rect x="90" y="132" width="20" height="20" rx="6" fill={look.skin} />
      </g>

      <g className="qm-head">
        {/* hair behind the head */}
        {persona === 'archivist' && (
          <g fill="#D9D5CF">
            <circle cx="100" cy="36" r="17" />
            <ellipse cx="62" cy="88" rx="12" ry="22" />
            <ellipse cx="138" cy="88" rx="12" ry="22" />
          </g>
        )}
        <ellipse cx="52" cy="98" rx="7" ry="10" fill={look.skin} />
        <ellipse cx="148" cy="98" rx="7" ry="10" fill={look.skin} />
        {pirate && <circle cx="150" cy="110" r="3.6" fill="none" stroke="#E2B640" strokeWidth="2.4" />}
        <ellipse cx="100" cy="94" rx="47" ry="52" fill={look.skin} />

        {/* hair / hats on top */}
        {persona === 'archivist' && <path d="M55,82 Q58,44 100,42 Q142,44 145,82 Q132,60 100,58 Q68,60 55,82 Z" fill="#E4E0DA" />}
        {deadpan && <path d="M54,84 Q54,40 100,40 Q148,40 146,80 Q130,58 92,60 Q72,62 62,72 Q58,78 54,84 Z" fill="#2B2B2B" />}
        {pirate && (
          <g>
            <path d="M34,64 Q100,8 166,64 Q100,46 34,64 Z" fill="#1E2227" />
            <path d="M38,62 Q100,40 162,62" fill="none" stroke="#E2B640" strokeWidth="3" />
            <circle cx="100" cy="40" r="7" fill="#F4F1EA" />
            <path d="M96,48 L104,48" stroke="#F4F1EA" strokeWidth="2.5" />
          </g>
        )}

        {/* brows */}
        <Brow x={82} y={74} raise={m.brow[0]} tilt={m.tilt} side={-1} color={browColor} />
        <Brow x={118} y={74} raise={m.brow[1]} tilt={m.tilt} side={1} color={browColor} />

        {/* eyes */}
        <Eye x={82} y={92} kind={m.eyes} look={m.look} lid={restLid} />
        <Eye x={118} y={92} kind={m.eyes} look={m.look} lid={restLid} patch={pirate} />

        {/* glasses */}
        {persona === 'archivist' && (
          <g fill="none" stroke="#B8892B" strokeWidth="2.6">
            <circle cx="82" cy="92" r="14" />
            <circle cx="118" cy="92" r="14" />
            <path d="M96,92 Q100,88 104,92" />
          </g>
        )}
        {deadpan && (
          <g fill="none" stroke="#1E2227" strokeWidth="3">
            <rect x="67" y="82" width="30" height="21" rx="3" />
            <rect x="103" y="82" width="30" height="21" rx="3" />
            <path d="M97,90 L103,90" />
          </g>
        )}

        {/* cheeks */}
        {['happy', 'excited', 'proud'].includes(mood) && (
          <g fill={look.cheek} opacity="0.55">
            <ellipse cx="70" cy="114" rx="8" ry="5" />
            <ellipse cx="130" cy="114" rx="8" ry="5" />
          </g>
        )}

        {/* nose */}
        <path d="M100,98 Q104,108 98,112" fill="none" stroke="rgba(0,0,0,0.18)" strokeWidth="2.4" strokeLinecap="round" />

        {/* beard (behind the mouth) */}
        {pirate && (
          <g>
            <path d="M56,108 Q60,160 100,166 Q140,160 144,108 Q132,128 100,130 Q68,128 56,108 Z" fill="#6B3E1E" />
            {/* lip area kept clear so the mouth (and lip-sync) stays visible */}
            <ellipse cx="100" cy="137" rx="17" ry="9" fill={look.skin} />
            <path d="M78,128 Q90,121 100,127 Q110,121 122,128 Q110,131 100,129 Q90,131 78,128 Z" fill="#5A3418" />
          </g>
        )}
        {persona === 'archivist' && <path d="M84,118 Q100,112 116,118" fill="none" stroke="#D9D5CF" strokeWidth="5" strokeLinecap="round" />}

        {/* mouth */}
        <path className="qm-mouth" d={mouthPath(100, pirate ? 136 : 126, deadpan ? 11 : 13, curve, open)}
          fill="#7A2E2E" stroke="#3A1E1E" strokeWidth="2.2" strokeLinejoin="round" />

        {/* extras */}
        {mood === 'sad' && <path className="qm-sweat" d="M146,70 Q152,82 146,86 Q140,82 146,70 Z" fill="#8EC5FF" />}
        {mood === 'thinking' && (
          <g className="qm-think" fill="#C5CAD3">
            <circle cx="150" cy="52" r="4" />
            <circle cx="162" cy="38" r="5.5" />
            <circle cx="178" cy="22" r="7" />
          </g>
        )}
        {mood === 'excited' && (
          <g className="qm-spark" fill="#F5B932">
            <path d="M34,40 l3,8 8,3 -8,3 -3,8 -3,-8 -8,-3 8,-3 Z" />
            <path d="M168,30 l2,6 6,2 -6,2 -2,6 -2,-6 -6,-2 6,-2 Z" />
            <path d="M172,118 l2,5 5,2 -5,2 -2,5 -2,-5 -5,-2 5,-2 Z" />
          </g>
        )}
      </g>
    </svg>
  );
}

// Character + name + speech bubble, used at the top of the play and results screens.
export function QuizmasterStage({ persona, name, line, mood, voice }) {
  return (
    <div className={`qm-stage${voice?.speaking ? ' speaking' : ''}`}>
      <Character persona={persona} mood={mood} level={voice?.level || 0} />
      <div className="qm-talk">
        <div className="qm-head-row">
          <strong className="qm-name">{name}</strong>
          {voice && <VoiceToggle voice={voice} />}
        </div>
        {line && (
          <p className="qm-bubble" aria-live="polite">{line}</p>
        )}
      </div>
    </div>
  );
}

// Map a result to a final mood.
export function verdictMood(correct, total) {
  const pct = total ? correct / total : 0;
  return pct >= 0.8 ? 'proud' : pct >= 0.5 ? 'happy' : 'disappointed';
}

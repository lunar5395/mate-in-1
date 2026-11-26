#!/usr/bin/env python3
"""Mate in 1: game server with accounts, a shared leaderboard, personal stats
and achievements.

Standard library only (Python 3.9+), with data in SQLite.

    python3 server.py                      # http://127.0.0.1:8000
    python3 server.py --host 0.0.0.0 --port 8080 --db /var/lib/mate-in-1/db.sqlite3

The game itself is index.html, served at "/". Opened directly as a file (or
from any other static server) it still works, with local-only players.

Security model, in short:
  * Passwords are hashed with scrypt (random salt per user) and never stored
    or logged in plain text. Login compares in constant time and does the same
    hashing work for unknown usernames.
  * Sessions are random 256-bit tokens in an HttpOnly, SameSite=Strict cookie.
    Only a SHA-256 of the token is stored, so a leaked database cannot be used
    to sign in. Sessions last 30 days and are deleted on sign-out, password
    change and account deletion.
  * Every state-changing request must be a same-origin JSON POST carrying the
    X-Mate-In-1 header, which a cross-site page cannot send (CSRF).
  * Failed logins and sign-ups are rate-limited per IP and per username.
  * Scores are computed here from the per-puzzle record the game sends, and
    checked against the game's rules. A determined player can still forge a
    plausible record, because the game runs in their browser; see README.
  * The page is served with a Content-Security-Policy that allows only its own
    inline scripts (by hash) and same-origin requests.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))

SESSION_COOKIE = 'mi1_session'
SESSION_DAYS = 30
MAX_BODY = 64 * 1024
USERNAME_RE = re.compile(r'^[A-Za-z0-9_.-]{3,20}$')
PASSWORD_MIN, PASSWORD_MAX = 8, 128
MODES = ('timeAttack', 'sprint')
END_REASONS = {'timeAttack': ('time', 'errors'), 'sprint': ('complete', 'time', 'errors')}
TIMING_SLACK_MS = 3_000          # clock jitter allowed when checking a run against the time limit

# scrypt: N=2^14, r=8 uses 16 MB and takes ~50 ms. Parameters are stored with
# each hash so they can be raised later without breaking old accounts.
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_LEN = 2 ** 14, 8, 1, 32


def now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------
# The game: rules and puzzle metadata are read from index.html, so the game
# file stays the single source of truth.
# ---------------------------------------------------------------------------
class Game:
    def __init__(self, index_path: str):
        self.path = index_path
        self._mtime = None
        self._lock = threading.Lock()
        self.reload()

    def reload(self) -> None:
        with self._lock:
            mtime = os.stat(self.path).st_mtime_ns
            if mtime == self._mtime:
                return
            with open(self.path, 'rb') as f:
                raw = f.read()
            html = raw.decode('utf-8')
            self.html = raw
            self.puzzles = parse_puzzles(html)
            self.config = parse_config(html)
            self.csp = build_csp(html)
            self._mtime = mtime

    def fresh(self) -> 'Game':
        self.reload()
        return self


PUZZLE_RE = re.compile(r'\{ id: (\d+), fen: "[^"]+"(?:, difficulty: (\d))?(?:, theme: ("(?:[^"\\]|\\.)*"))?')


def parse_puzzles(html: str) -> dict[int, dict]:
    start = html.index('const PUZZLES = Object.freeze([')
    end = html.index(']);', start)
    out = {}
    for m in PUZZLE_RE.finditer(html, start, end):
        pid = int(m.group(1))
        out[pid] = {
            'difficulty': int(m.group(2)) if m.group(2) else 2,
            'theme': json.loads(m.group(3)) if m.group(3) else '',
        }
    if len(out) < 10:
        raise RuntimeError('could not read the puzzle list from index.html')
    return out


def parse_config(html: str) -> dict[str, int]:
    def num(name: str) -> int:
        m = re.search(name + r':\s*([\d_]+)', html)
        if not m:
            raise RuntimeError(f'could not read CONFIG.{name} from index.html')
        return int(m.group(1).replace('_', ''))
    return {k: num(k) for k in ('timeLimitMs', 'sprintCount', 'sprintPenaltyMs', 'maxErrors')}


def build_csp(html: str) -> str:
    """Allow exactly the page's own inline scripts, by hash."""
    hashes = []
    for body in re.findall(r'<script\b[^>]*>(.*?)</script>', html, re.S):
        digest = base64.b64encode(hashlib.sha256(body.encode('utf-8')).digest()).decode()
        hashes.append(f"'sha256-{digest}'")
    return '; '.join([
        "default-src 'none'",
        "script-src " + ' '.join(hashes),
        "style-src 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ])


# ---------------------------------------------------------------------------
# Scoring: turn the game's per-puzzle record into a checked run.
# ---------------------------------------------------------------------------
class BadRun(ValueError):
    pass


def score_run(payload: dict, puzzles: dict[int, dict], cfg: dict[str, int]) -> dict:
    """Validate a run and compute its result. Pure; raises BadRun.

    payload = { mode, endReason, attempts: [{ id, m, ok, wrong, ms }] }, one
    attempt per puzzle shown, in order: puzzle id, mirrored (bool), solved
    (bool), wrong moves made on it, and active milliseconds spent on it.
    """
    if not isinstance(payload, dict):
        raise BadRun('run must be an object')
    mode = payload.get('mode')
    if mode not in MODES:
        raise BadRun('unknown mode')
    end = payload.get('endReason')
    if end not in END_REASONS[mode]:
        raise BadRun('bad end reason for this mode')
    attempts = payload.get('attempts')
    if not isinstance(attempts, list) or not 1 <= len(attempts) <= 500:
        raise BadRun('attempts must be a list of 1-500 puzzles')
    clean = []
    for i, a in enumerate(attempts):
        if not isinstance(a, dict):
            raise BadRun(f'attempt {i} is not an object')
        pid, m, ok, wrong, ms = a.get('id'), a.get('m'), a.get('ok'), a.get('wrong'), a.get('ms')
        if type(pid) is not int or pid not in puzzles:
            raise BadRun(f'attempt {i}: unknown puzzle')
        if type(m) is not bool or type(ok) is not bool:
            raise BadRun(f'attempt {i}: m and ok must be booleans')
        if type(wrong) is not int or not 0 <= wrong <= cfg['maxErrors']:
            raise BadRun(f'attempt {i}: bad wrong-move count')
        if type(ms) is not int or not 0 <= ms <= cfg['timeLimitMs'] + TIMING_SLACK_MS:
            raise BadRun(f'attempt {i}: bad time')
        if not ok and i != len(attempts) - 1:
            raise BadRun('only the last puzzle of a run can be unsolved')
        clean.append({'id': pid, 'm': m, 'ok': ok, 'wrong': wrong, 'ms': ms})

    solved = sum(a['ok'] for a in clean)
    errors = sum(a['wrong'] for a in clean)
    active = sum(a['ms'] for a in clean)
    last = clean[-1]
    if errors > cfg['maxErrors']:
        raise BadRun('more errors than the game allows')
    if (errors == cfg['maxErrors']) != (end == 'errors'):
        raise BadRun('the error count does not match how the run ended')
    if end == 'errors' and (last['ok'] or last['wrong'] == 0):
        raise BadRun('a run ended by errors must end on a wrong move')
    if end == 'time' and last['ok']:
        raise BadRun('a run that ran out of time must end mid-puzzle')
    penalty = errors * cfg['sprintPenaltyMs'] if mode == 'sprint' else 0
    if active + penalty > cfg['timeLimitMs'] + TIMING_SLACK_MS:
        raise BadRun('run is longer than the time limit')
    if mode == 'sprint':
        if len(clean) > cfg['sprintCount']:
            raise BadRun('too many puzzles for a Sprint')
        if end == 'complete' and (solved != cfg['sprintCount'] or not last['ok']):
            raise BadRun('a complete Sprint solves every puzzle')
        if end != 'complete' and solved >= cfg['sprintCount']:
            raise BadRun('a Sprint that solved every puzzle is complete')

    streak = best_streak = 0
    for a in clean:
        if a['wrong']:
            streak = 0
        if a['ok']:
            streak += 1
            best_streak = max(best_streak, streak)
    finished = mode == 'timeAttack' or end == 'complete'
    return {
        'mode': mode, 'endReason': end, 'attempts': clean,
        'solved': solved, 'errors': errors, 'activeMs': active,
        'finished': finished,
        'scoreMs': active + penalty if mode == 'sprint' and finished else None,
        'bestStreak': best_streak,
    }


# ---------------------------------------------------------------------------
# Passwords, sessions, rate limits
# ---------------------------------------------------------------------------
def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_LEN)
    return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(dk)}'


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, want = stored.split('$')
        if algo != 'scrypt':
            return False
        want_b = base64.b64decode(want)
        got = hashlib.scrypt(password.encode('utf-8'), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(want_b))
        return hmac.compare_digest(got, want_b)
    except (ValueError, TypeError):
        return False


DUMMY_HASH = hash_password(secrets.token_hex(16))   # so unknown usernames cost the same as known ones


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RateLimiter:
    """Allow at most `limit` events per `window` seconds for each key."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self.events: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def _trim(self, q: deque, t: float) -> None:
        while q and q[0] <= t - self.window:
            q.popleft()

    def retry_after(self, key: str) -> int:
        """Seconds until `key` may try again (0 = allowed now)."""
        t = time.monotonic()
        with self.lock:
            q = self.events.get(key)
            if not q:
                return 0
            self._trim(q, t)
            if len(q) < self.limit:
                return 0
            return int(q[0] + self.window - t) + 1

    def add(self, key: str) -> None:
        t = time.monotonic()
        with self.lock:
            q = self.events[key]
            self._trim(q, t)
            q.append(t)

    def clear(self, key: str) -> None:
        with self.lock:
            self.events.pop(key, None)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pw_hash TEXT NOT NULL,
  created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created INTEGER NOT NULL,
  expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  client_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  end_reason TEXT NOT NULL,
  at INTEGER NOT NULL,
  solved INTEGER NOT NULL,
  errors INTEGER NOT NULL,
  finished INTEGER NOT NULL,
  score_ms INTEGER,
  active_ms INTEGER NOT NULL,
  best_streak INTEGER NOT NULL,
  UNIQUE (user_id, client_id)
);
CREATE INDEX IF NOT EXISTS runs_mode_user ON runs(mode, user_id);
CREATE TABLE IF NOT EXISTS attempts (
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL,
  seq INTEGER NOT NULL,
  puzzle_id INTEGER NOT NULL,
  mirrored INTEGER NOT NULL,
  solved INTEGER NOT NULL,
  wrong INTEGER NOT NULL,
  ms INTEGER NOT NULL,
  PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS attempts_user ON attempts(user_id);
CREATE TABLE IF NOT EXISTS achievements (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  at INTEGER NOT NULL,
  PRIMARY KEY (user_id, key)
);
"""


class DB:
    def __init__(self, path: str):
        self.path = path
        if path != ':memory:':
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with closing(self.connect()) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)   # autocommit; explicit BEGIN for writes
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA busy_timeout=15000')
        return c


# ---------------------------------------------------------------------------
# Achievements. Each check gets the player's aggregates and returns
# (current, target); the achievement is earned when current >= target.
# ---------------------------------------------------------------------------
SPECIAL_THEMES = ('en passant', 'castling', 'underpromotion')
ACHIEVEMENTS = [
    ('first_mate', 'First mate', 'Solve your first puzzle.', lambda a: (a['solved'], 1)),
    ('solved_100', 'Century', 'Solve 100 puzzles.', lambda a: (a['solved'], 100)),
    ('solved_500', 'Mate machine', 'Solve 500 puzzles.', lambda a: (a['solved'], 500)),
    ('runs_25', 'Regular', 'Play 25 runs.', lambda a: (a['runs'], 25)),
    ('ta_10', 'Double digits', 'Solve 10 in one Time Attack.', lambda a: (a['ta_best'], 10)),
    ('ta_20', 'Twenty in two', 'Solve 20 in one Time Attack.', lambda a: (a['ta_best'], 20)),
    ('ta_30', 'Blitz master', 'Solve 30 in one Time Attack.', lambda a: (a['ta_best'], 30)),
    ('sprint_done', 'Sprinter', 'Finish a Sprint.', lambda a: (a['sprints_finished'], 1)),
    ('sprint_60', 'Under a minute', 'Finish a Sprint in under 1:00.', lambda a: (int(a['sprint_best'] is not None and a['sprint_best'] < 60_000), 1)),
    ('sprint_30', 'Lightning', 'Finish a Sprint in under 0:30.', lambda a: (int(a['sprint_best'] is not None and a['sprint_best'] < 30_000), 1)),
    ('flawless_sprint', 'Flawless', 'Finish a Sprint without an error.', lambda a: (a['flawless_sprints'], 1)),
    ('streak_15', 'On fire', 'Solve 15 in a row without an error.', lambda a: (a['best_streak'], 15)),
    ('streak_30', 'Unstoppable', 'Solve 30 in a row without an error.', lambda a: (a['best_streak'], 30)),
    ('hard_25', 'Hard case', 'Solve 25 hard puzzles.', lambda a: (a['hard_solved'], 25)),
    ('quick_hard', 'Snap', 'Solve a hard puzzle in under 3 seconds.', lambda a: (a['quick_hard'], 1)),
    ('patterns_15', 'Pattern collector', 'Solve 15 different mate patterns.', lambda a: (a['themes_solved'], 15)),
    ('special', 'Rule lawyer', 'Solve an en passant, a castling and an underpromotion mate.', lambda a: (a['special_solved'], 3)),
]


def aggregates(c: sqlite3.Connection, uid: int, puzzles: dict[int, dict]) -> dict:
    r = c.execute("""SELECT COUNT(*) runs,
        COALESCE(MAX(CASE WHEN mode='timeAttack' THEN solved END), 0) ta_best,
        MIN(CASE WHEN mode='sprint' AND finished THEN score_ms END) sprint_best,
        COALESCE(SUM(mode='sprint' AND finished), 0) sprints_finished,
        COALESCE(SUM(mode='sprint' AND finished AND errors=0), 0) flawless_sprints,
        COALESCE(MAX(best_streak), 0) best_streak
        FROM runs WHERE user_id=?""", (uid,)).fetchone()
    agg = dict(r)
    solved_ids = defaultdict(lambda: {'n': 0, 'fast': None})
    for row in c.execute('SELECT puzzle_id, COUNT(*) n, MIN(ms) fast FROM attempts WHERE user_id=? AND solved GROUP BY puzzle_id', (uid,)):
        solved_ids[row['puzzle_id']] = {'n': row['n'], 'fast': row['fast']}
    agg['solved'] = sum(v['n'] for v in solved_ids.values())
    themes = {puzzles[p]['theme'] for p in solved_ids if p in puzzles and puzzles[p]['theme']}
    agg['themes_solved'] = len(themes)
    agg['special_solved'] = sum(t in themes for t in SPECIAL_THEMES)
    hard = [v for p, v in solved_ids.items() if p in puzzles and puzzles[p]['difficulty'] == 3]
    agg['hard_solved'] = sum(v['n'] for v in hard)
    agg['quick_hard'] = int(any(v['fast'] is not None and v['fast'] < 3_000 for v in hard))
    return agg


def achievement_list(c: sqlite3.Connection, uid: int, puzzles: dict[int, dict]) -> list[dict]:
    agg = aggregates(c, uid, puzzles)
    earned = {row['key']: row['at'] for row in c.execute('SELECT key, at FROM achievements WHERE user_id=?', (uid,))}
    out = []
    for key, title, desc, check in ACHIEVEMENTS:
        cur, target = check(agg)
        out.append({'key': key, 'title': title, 'desc': desc, 'earnedAt': earned.get(key),
                    'progress': [min(cur, target), target]})
    return out


def award_achievements(c: sqlite3.Connection, uid: int, puzzles: dict[int, dict], at: int) -> list[dict]:
    """Store newly earned achievements and return them."""
    new = []
    for a in achievement_list(c, uid, puzzles):
        if a['earnedAt'] is None and a['progress'][0] >= a['progress'][1]:
            c.execute('INSERT OR IGNORE INTO achievements (user_id, key, at) VALUES (?, ?, ?)', (uid, a['key'], at))
            new.append({'key': a['key'], 'title': a['title'], 'desc': a['desc']})
    return new


# ---------------------------------------------------------------------------
# Leaderboard and stats queries
# ---------------------------------------------------------------------------
def leaderboard_rows(c: sqlite3.Connection, mode: str) -> list[dict]:
    """One row per player with a best in `mode`, best first. Ties go to whoever
    reached the score first (same rule as the offline leaderboard)."""
    if mode == 'timeAttack':
        sql = """WITH agg AS (SELECT user_id, MAX(solved) best, COUNT(*) runs, AVG(solved) avg
                   FROM runs WHERE mode='timeAttack' GROUP BY user_id),
                 firsts AS (SELECT r.user_id, MIN(r.at) best_at FROM runs r JOIN agg a ON a.user_id=r.user_id
                   WHERE r.mode='timeAttack' AND r.solved=a.best GROUP BY r.user_id)
                 SELECT u.id uid, u.username, a.best, a.runs, a.avg, NULL finished, f.best_at
                 FROM agg a JOIN firsts f ON f.user_id=a.user_id JOIN users u ON u.id=a.user_id
                 WHERE a.best > 0 ORDER BY a.best DESC, f.best_at ASC, u.username COLLATE NOCASE"""
    else:
        sql = """WITH agg AS (SELECT user_id, MIN(CASE WHEN finished THEN score_ms END) best, COUNT(*) runs,
                   SUM(finished) finished FROM runs WHERE mode='sprint' GROUP BY user_id),
                 firsts AS (SELECT r.user_id, MIN(r.at) best_at FROM runs r JOIN agg a ON a.user_id=r.user_id
                   WHERE r.mode='sprint' AND r.finished AND r.score_ms=a.best GROUP BY r.user_id)
                 SELECT u.id uid, u.username, a.best, a.runs, NULL avg, a.finished, f.best_at
                 FROM agg a JOIN firsts f ON f.user_id=a.user_id JOIN users u ON u.id=a.user_id
                 WHERE a.best IS NOT NULL ORDER BY a.best ASC, f.best_at ASC, u.username COLLATE NOCASE"""
    rows = []
    for i, r in enumerate(c.execute(sql)):
        rows.append({'rank': i + 1, 'uid': r['uid'], 'username': r['username'], 'best': r['best'], 'runs': r['runs'],
                     'avg': round(r['avg'], 1) if r['avg'] is not None else None, 'finished': r['finished']})
    return rows


def public_row(r: dict, uid: int | None) -> dict:
    out = {k: v for k, v in r.items() if k != 'uid'}
    out['me'] = r['uid'] == uid
    return out


def run_json(r: sqlite3.Row) -> dict:
    return {'mode': r['mode'], 'at': r['at'], 'solved': r['solved'], 'errors': r['errors'],
            'finished': bool(r['finished']), 'scoreMs': r['score_ms'], 'endReason': r['end_reason']}


def bests_for(c: sqlite3.Connection, uid: int) -> dict:
    r = c.execute("""SELECT MAX(CASE WHEN mode='timeAttack' AND solved>0 THEN solved END) ta,
                       MIN(CASE WHEN mode='sprint' AND finished THEN score_ms END) sp FROM runs WHERE user_id=?""", (uid,)).fetchone()
    return {'timeAttack': r['ta'], 'sprint': r['sp']}


DIFFICULTY_LABELS = {1: 'Easy', 2: 'Medium', 3: 'Hard'}


def stats_for(c: sqlite3.Connection, uid: int, puzzles: dict[int, dict]) -> dict:
    user = c.execute('SELECT username, created FROM users WHERE id=?', (uid,)).fetchone()
    t = c.execute("""SELECT COUNT(*) attempts, COALESCE(SUM(solved), 0) solved, COALESCE(SUM(wrong), 0) wrong,
                       COALESCE(SUM(solved AND wrong=0), 0) first_try, COALESCE(SUM(ms), 0) play_ms,
                       AVG(CASE WHEN solved THEN ms END) avg_ms, MIN(CASE WHEN solved THEN ms END) fastest
                     FROM attempts WHERE user_id=?""", (uid,)).fetchone()
    runs = c.execute('SELECT COUNT(*) n, COALESCE(MAX(best_streak), 0) streak FROM runs WHERE user_id=?', (uid,)).fetchone()
    moves = t['solved'] + t['wrong']
    totals = {
        'runs': runs['n'], 'attempts': t['attempts'], 'solved': t['solved'], 'wrong': t['wrong'],
        'firstTry': t['first_try'], 'accuracy': round(100 * t['solved'] / moves) if moves else None,
        'avgSolveMs': round(t['avg_ms']) if t['avg_ms'] is not None else None, 'fastestMs': t['fastest'],
        'bestStreak': runs['streak'], 'playMs': t['play_ms'],
    }
    modes = {}
    for mode in MODES:
        board = leaderboard_rows(c, mode)
        me = next((r for r in board if r['uid'] == uid), None)
        agg = c.execute('SELECT COUNT(*) runs, AVG(solved) avg, COALESCE(SUM(finished), 0) fin FROM runs WHERE user_id=? AND mode=?', (uid, mode)).fetchone()
        modes[mode] = {'best': me['best'] if me else None, 'rank': me['rank'] if me else None, 'of': len(board),
                       'runs': agg['runs'], 'avg': round(agg['avg'], 1) if agg['avg'] is not None else None, 'finished': agg['fin']}
    by_diff = {d: {'level': d, 'label': lab, 'attempts': 0, 'solved': 0, 'firstTry': 0, 'ms': 0} for d, lab in DIFFICULTY_LABELS.items()}
    by_theme: dict[str, dict] = {}
    for r in c.execute("""SELECT puzzle_id, COUNT(*) n, SUM(solved) s, SUM(solved AND wrong=0) f,
                            SUM(CASE WHEN solved THEN ms ELSE 0 END) ms FROM attempts WHERE user_id=? GROUP BY puzzle_id""", (uid,)):
        meta = puzzles.get(r['puzzle_id'])
        if not meta:
            continue
        for bucket in (by_diff.get(meta['difficulty']), by_theme.setdefault(meta['theme'] or 'other', {'theme': meta['theme'] or 'other', 'attempts': 0, 'solved': 0, 'firstTry': 0, 'ms': 0})):
            if bucket is None:
                continue
            bucket['attempts'] += r['n']
            bucket['solved'] += r['s']
            bucket['firstTry'] += r['f']
            bucket['ms'] += r['ms']

    def finish(b: dict) -> dict:
        b = dict(b)
        b['avgMs'] = round(b.pop('ms') / b['solved']) if b['solved'] else None
        return b
    progress = {}
    for mode in MODES:
        if mode == 'timeAttack':
            rows = c.execute("SELECT at, solved v FROM runs WHERE user_id=? AND mode='timeAttack' ORDER BY at DESC, id DESC LIMIT 30", (uid,))
        else:
            rows = c.execute("SELECT at, score_ms v FROM runs WHERE user_id=? AND mode='sprint' AND finished ORDER BY at DESC, id DESC LIMIT 30", (uid,))
        progress[mode] = [{'at': r['at'], 'value': r['v']} for r in rows][::-1]
    recent = [run_json(r) for r in c.execute('SELECT * FROM runs WHERE user_id=? ORDER BY at DESC, id DESC LIMIT 10', (uid,))]
    return {
        'user': {'username': user['username'], 'created': user['created']},
        'totals': totals, 'modes': modes,
        'difficulty': [finish(b) for b in by_diff.values()],
        'themes': sorted((finish(b) for b in by_theme.values()), key=lambda b: (-b['attempts'], b['theme'])),
        'progress': progress, 'recent': recent,
        'achievements': achievement_list(c, uid, puzzles),
    }


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status: int, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}


class App:
    def __init__(self, index_path: str, db_path: str, secure_cookies: bool = False, trust_proxy: bool = False):
        self.game = Game(index_path)
        self.db = DB(db_path)
        self.secure_cookies = secure_cookies
        self.trust_proxy = trust_proxy
        self.login_ip = RateLimiter(30, 15 * 60)       # failed logins per IP
        self.login_user = RateLimiter(10, 15 * 60)     # failed logins per username
        self.signup_ip = RateLimiter(20, 60 * 60)      # sign-up attempts per IP (also slows username probing)
        self._last_cleanup = 0.0

    def cleanup(self) -> None:
        if time.monotonic() - self._last_cleanup < 3600:
            return
        self._last_cleanup = time.monotonic()
        with closing(self.db.connect()) as c:
            c.execute('DELETE FROM sessions WHERE expires < ?', (now_ms(),))


class Handler(BaseHTTPRequestHandler):
    server_version = 'MateIn1'
    sys_version = ''
    app: App   # set on the subclass made by make_server

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt: str, *args) -> None:   # paths only; never bodies or cookies
        if not getattr(self.server, 'quiet', False):
            sys.stderr.write('%s - %s\n' % (self.client_ip(), fmt % args))

    def client_ip(self) -> str:
        if self.app.trust_proxy:
            fwd = self.headers.get('X-Forwarded-For', '')
            if fwd:
                return fwd.split(',')[0].strip()
        return self.client_address[0]

    def secure(self) -> bool:
        if self.app.secure_cookies:
            return True
        return self.app.trust_proxy and self.headers.get('X-Forwarded-Proto', '') == 'https'

    def common_headers(self) -> None:
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Opener-Policy', 'same-origin')

    def send_json(self, status: int, data, headers: dict | None = None) -> None:
        body = json.dumps(data, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.common_headers()
        for k, v in (headers or {}).items():
            if isinstance(v, list):
                for item in v:
                    self.send_header(k, item)
            else:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def session_cookie(self, token: str | None) -> str:
        attrs = ['Path=/', 'HttpOnly', 'SameSite=Strict']
        if self.secure():
            attrs.append('Secure')
        if token is None:
            return f'{SESSION_COOKIE}=; Max-Age=0; ' + '; '.join(attrs)
        return f'{SESSION_COOKIE}={token}; Max-Age={SESSION_DAYS * 86400}; ' + '; '.join(attrs)

    def cookie_token(self) -> str | None:
        for part in self.headers.get('Cookie', '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == SESSION_COOKIE and value:
                return value
        return None

    def current_user(self, c: sqlite3.Connection) -> sqlite3.Row | None:
        token = self.cookie_token()
        if not token or len(token) > 100:
            return None
        return c.execute("""SELECT u.id, u.username, u.created, u.pw_hash FROM sessions s JOIN users u ON u.id=s.user_id
                            WHERE s.token_hash=? AND s.expires > ?""", (token_hash(token), now_ms())).fetchone()

    def require_user(self, c: sqlite3.Connection) -> sqlite3.Row:
        u = self.current_user(c)
        if not u:
            raise ApiError(401, 'Please sign in.')
        return u

    def read_json(self):
        """Body of a state-changing request, after the CSRF and size checks."""
        if self.headers.get('X-Mate-In-1') != '1':
            raise ApiError(403, 'Missing request header.')
        origin = self.headers.get('Origin')
        if origin:
            host = self.headers.get('Host', '')
            if urlsplit(origin).netloc != host:
                raise ApiError(403, 'Cross-origin request refused.')
        if not self.headers.get('Content-Type', '').split(';')[0].strip() == 'application/json':
            raise ApiError(415, 'Send JSON.')
        if 'chunked' in self.headers.get('Transfer-Encoding', '').lower():
            raise ApiError(411, 'Content-Length required.')
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError:
            raise ApiError(411, 'Content-Length required.')
        if length < 0 or length > MAX_BODY:
            raise ApiError(413, 'Request too large.')
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode('utf-8')) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, 'Invalid JSON.')

    # -- dispatch -----------------------------------------------------------
    def do_GET(self) -> None:
        self.dispatch('GET')

    def do_POST(self) -> None:
        self.dispatch('POST')

    def dispatch(self, method: str) -> None:
        url = urlsplit(self.path)
        path = url.path
        try:
            self.app.cleanup()
            if method == 'GET' and path in ('/', '/index.html'):
                return self.serve_index()
            route = ROUTES.get((method, path))
            if route is None:
                if any(p == path for (_, p) in ROUTES):
                    raise ApiError(405, 'Method not allowed.')
                raise ApiError(404, 'Not found.')
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            body = self.read_json() if method == 'POST' else None
            c = self.app.db.connect()
            try:
                status, data, headers = route(self, c, body, query)
            finally:
                if c.in_transaction:      # a route failed half-way: undo its writes
                    c.rollback()
                c.close()
            self.send_json(status, data, headers)
        except ApiError as e:
            self.send_json(e.status, {'error': e.message}, e.headers)
        except Exception:   # never leak internals
            import traceback
            traceback.print_exc()
            self.send_json(500, {'error': 'Server error.'})

    def serve_index(self) -> None:
        game = self.app.game.fresh()
        body = game.html
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Content-Security-Policy', game.csp)
        self.common_headers()
        self.end_headers()
        self.wfile.write(body)


# -- routes: each returns (status, json, headers) ------------------------------
def api_me(h: Handler, c, body, q):
    u = h.current_user(c)
    data = {'service': 'mate-in-1', 'user': None}
    if u:
        data['user'] = {'username': u['username'], 'created': u['created']}
        data['bests'] = bests_for(c, u['id'])
    return 200, data, {}


def _credentials(body) -> tuple[str, str]:
    if not isinstance(body, dict):
        raise ApiError(400, 'Send a username and password.')
    username, password = body.get('username'), body.get('password')
    if not isinstance(username, str) or not isinstance(password, str):
        raise ApiError(400, 'Send a username and password.')
    return username.strip(), password


def _start_session(c, uid: int) -> str:
    token = secrets.token_urlsafe(32)
    t = now_ms()
    c.execute('INSERT INTO sessions (token_hash, user_id, created, expires) VALUES (?, ?, ?, ?)',
              (token_hash(token), uid, t, t + SESSION_DAYS * 86400_000))
    return token


def check_new_password(password: str, username: str) -> None:
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise ApiError(400, f'Use a password of {PASSWORD_MIN}–{PASSWORD_MAX} characters.')
    if password.lower() == username.lower():
        raise ApiError(400, 'Your password can’t be your username.')


def api_register(h: Handler, c, body, q):
    username, password = _credentials(body)
    if not USERNAME_RE.match(username):
        raise ApiError(400, 'Usernames are 3–20 letters, digits, dots, dashes or underscores.')
    check_new_password(password, username)
    ip = h.client_ip()
    wait = h.app.signup_ip.retry_after(ip)
    if wait:
        raise ApiError(429, 'Too many sign-ups from here. Try again later.', {'Retry-After': str(wait)})
    h.app.signup_ip.add(ip)
    pw_hash = hash_password(password)
    try:
        c.execute('BEGIN IMMEDIATE')
        cur = c.execute('INSERT INTO users (username, pw_hash, created) VALUES (?, ?, ?)', (username, pw_hash, now_ms()))
        token = _start_session(c, cur.lastrowid)
        c.execute('COMMIT')
    except sqlite3.IntegrityError:
        c.execute('ROLLBACK')
        raise ApiError(409, 'That username is taken.')
    return 201, {'user': {'username': username}, 'bests': {'timeAttack': None, 'sprint': None}}, {'Set-Cookie': h.session_cookie(token)}


def api_login(h: Handler, c, body, q):
    username, password = _credentials(body)
    ip, ukey = h.client_ip(), 'u:' + username.lower()
    wait = max(h.app.login_ip.retry_after(ip), h.app.login_user.retry_after(ukey))
    if wait:
        raise ApiError(429, f'Too many failed sign-ins. Try again in {max(1, round(wait / 60))} min.', {'Retry-After': str(wait)})
    u = c.execute('SELECT id, username, pw_hash FROM users WHERE username=?', (username,)).fetchone() if len(password) <= PASSWORD_MAX else None
    ok = verify_password(password[:PASSWORD_MAX], u['pw_hash'] if u else DUMMY_HASH) and u is not None
    if not ok:
        h.app.login_ip.add(ip)
        h.app.login_user.add(ukey)
        raise ApiError(401, 'Wrong username or password.')
    h.app.login_user.clear(ukey)
    token = _start_session(c, u['id'])
    return 200, {'user': {'username': u['username']}, 'bests': bests_for(c, u['id'])}, {'Set-Cookie': h.session_cookie(token)}


def api_logout(h: Handler, c, body, q):
    token = h.cookie_token()
    if token:
        c.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash(token),))
    return 200, {'ok': True}, {'Set-Cookie': h.session_cookie(None)}


def api_password(h: Handler, c, body, q):
    u = h.require_user(c)
    if not isinstance(body, dict) or not isinstance(body.get('current'), str) or not isinstance(body.get('new'), str):
        raise ApiError(400, 'Send your current and new password.')
    ukey = 'u:' + u['username'].lower()
    wait = h.app.login_user.retry_after(ukey)
    if wait:
        raise ApiError(429, 'Too many failed attempts. Try again later.', {'Retry-After': str(wait)})
    if not verify_password(body['current'][:PASSWORD_MAX], u['pw_hash']):
        h.app.login_user.add(ukey)
        raise ApiError(403, 'Your current password is wrong.')
    check_new_password(body['new'], u['username'])
    c.execute('BEGIN IMMEDIATE')
    c.execute('UPDATE users SET pw_hash=? WHERE id=?', (hash_password(body['new']), u['id']))
    c.execute('DELETE FROM sessions WHERE user_id=?', (u['id'],))     # sign out everywhere else
    token = _start_session(c, u['id'])
    c.execute('COMMIT')
    return 200, {'ok': True}, {'Set-Cookie': h.session_cookie(token)}


def api_delete_account(h: Handler, c, body, q):
    u = h.require_user(c)
    if not isinstance(body, dict) or not isinstance(body.get('password'), str):
        raise ApiError(400, 'Confirm with your password.')
    if not verify_password(body['password'][:PASSWORD_MAX], u['pw_hash']):
        h.app.login_user.add('u:' + u['username'].lower())
        raise ApiError(403, 'Wrong password.')
    c.execute('BEGIN IMMEDIATE')
    c.execute('DELETE FROM attempts WHERE user_id=?', (u['id'],))
    c.execute('DELETE FROM users WHERE id=?', (u['id'],))           # cascades to sessions, runs, achievements
    c.execute('COMMIT')
    return 200, {'ok': True}, {'Set-Cookie': h.session_cookie(None)}


CLIENT_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')


def api_runs(h: Handler, c, body, q):
    u = h.require_user(c)
    game = h.app.game.fresh()
    if not isinstance(body, dict) or not isinstance(body.get('clientId'), str) or not CLIENT_ID_RE.match(body['clientId']):
        raise ApiError(400, 'Missing run id.')
    try:
        run = score_run(body, game.puzzles, game.config)
    except BadRun as e:
        raise ApiError(400, f'Run rejected: {e}.')
    t = now_ms()
    played = body.get('playedAt')
    at = played if type(played) is int and t - 7 * 86400_000 <= played <= t + 60_000 else t
    before = bests_for(c, u['id'])[run['mode']]
    c.execute('BEGIN IMMEDIATE')
    dup = c.execute('SELECT id FROM runs WHERE user_id=? AND client_id=?', (u['id'], body['clientId'])).fetchone()
    new_achievements = []
    if not dup:          # a retried upload of the same run is accepted once
        cur = c.execute("""INSERT INTO runs (user_id, client_id, mode, end_reason, at, solved, errors, finished, score_ms, active_ms, best_streak)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (u['id'], body['clientId'], run['mode'], run['endReason'], at, run['solved'], run['errors'],
                         int(run['finished']), run['scoreMs'], run['activeMs'], run['bestStreak']))
        c.executemany('INSERT INTO attempts (run_id, user_id, seq, puzzle_id, mirrored, solved, wrong, ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                      [(cur.lastrowid, u['id'], i, a['id'], int(a['m']), int(a['ok']), a['wrong'], a['ms']) for i, a in enumerate(run['attempts'])])
        new_achievements = award_achievements(c, u['id'], game.puzzles, t)
    c.execute('COMMIT')
    score = run['solved'] if run['mode'] == 'timeAttack' else run['scoreMs']
    if run['mode'] == 'timeAttack':
        new_best = not dup and score > 0 and (before is None or score > before)
    else:
        new_best = not dup and score is not None and (before is None or score < before)
    board = leaderboard_rows(c, run['mode'])
    me = next((r for r in board if r['uid'] == u['id']), None)
    return 200, {
        'duplicate': bool(dup),
        'run': {'mode': run['mode'], 'solved': run['solved'], 'errors': run['errors'], 'finished': run['finished'], 'scoreMs': run['scoreMs']},
        'newBest': new_best,
        'bests': bests_for(c, u['id']),
        'rank': {'rank': me['rank'], 'of': len(board)} if me else None,
        'achievements': new_achievements,
    }, {}


def api_leaderboard(h: Handler, c, body, q):
    mode = q.get('mode', 'timeAttack')
    if mode not in MODES:
        raise ApiError(400, 'Unknown mode.')
    u = h.current_user(c)
    uid = u['id'] if u else None
    board = leaderboard_rows(c, mode)
    top = [public_row(r, uid) for r in board[:50]]
    me = next((public_row(r, uid) for r in board if r['uid'] == uid), None)
    recent = []
    if u:
        recent = [run_json(r) for r in c.execute('SELECT * FROM runs WHERE user_id=? AND mode=? ORDER BY at DESC, id DESC LIMIT 5', (uid, mode))]
    return 200, {'mode': mode, 'players': len(board), 'rows': top, 'me': me, 'recent': recent}, {}


def api_stats(h: Handler, c, body, q):
    u = h.require_user(c)
    return 200, stats_for(c, u['id'], h.app.game.fresh().puzzles), {}


ROUTES = {
    ('GET', '/api/me'): api_me,
    ('POST', '/api/register'): api_register,
    ('POST', '/api/login'): api_login,
    ('POST', '/api/logout'): api_logout,
    ('POST', '/api/password'): api_password,
    ('POST', '/api/account/delete'): api_delete_account,
    ('POST', '/api/runs'): api_runs,
    ('GET', '/api/leaderboard'): api_leaderboard,
    ('GET', '/api/stats'): api_stats,
}


def make_server(host: str, port: int, app: App, quiet: bool = False) -> ThreadingHTTPServer:
    handler = type('BoundHandler', (Handler,), {'app': app})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    srv.quiet = quiet
    return srv


def reset_password(db_path: str, username: str) -> int:
    """Admin command for a player who forgot their password (there is no email)."""
    import getpass
    db = DB(db_path)
    with closing(db.connect()) as c:
        u = c.execute('SELECT id, username FROM users WHERE username=?', (username,)).fetchone()
        if not u:
            print(f'No player called {username!r}.', file=sys.stderr)
            return 1
        pw = getpass.getpass(f'New password for {u["username"]}: ')
        if pw != getpass.getpass('Again: '):
            print('The passwords don’t match.', file=sys.stderr)
            return 1
        try:
            check_new_password(pw, u['username'])
        except ApiError as e:
            print(e.message, file=sys.stderr)
            return 1
        c.execute('BEGIN IMMEDIATE')
        c.execute('UPDATE users SET pw_hash=? WHERE id=?', (hash_password(pw), u['id']))
        c.execute('DELETE FROM sessions WHERE user_id=?', (u['id'],))
        c.execute('COMMIT')
    print(f'Password changed for {u["username"]}; they have been signed out everywhere.')
    return 0


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description='Mate in 1 game server (accounts, leaderboard, stats).')
    ap.add_argument('--host', default='127.0.0.1', help='address to listen on (default 127.0.0.1; use 0.0.0.0 for your network)')
    ap.add_argument('--port', type=int, default=8000)
    ap.add_argument('--db', default=os.path.join(HERE, 'data', 'mate-in-1.sqlite3'), help='SQLite database file')
    ap.add_argument('--index', default=os.path.join(HERE, 'index.html'), help='the game page to serve')
    ap.add_argument('--secure-cookies', action='store_true', help='mark the session cookie Secure (when served over HTTPS)')
    ap.add_argument('--trust-proxy', action='store_true', help='behind a reverse proxy: use X-Forwarded-For / X-Forwarded-Proto')
    ap.add_argument('--quiet', action='store_true', help='do not log requests')
    ap.add_argument('--reset-password', metavar='USERNAME', help='set a new password for a player (asks for it), sign them out everywhere, and exit')
    args = ap.parse_args(argv)
    if args.reset_password:
        sys.exit(reset_password(args.db, args.reset_password))
    app = App(args.index, args.db, secure_cookies=args.secure_cookies, trust_proxy=args.trust_proxy)
    srv = make_server(args.host, args.port, app, quiet=args.quiet)
    print(f'Mate in 1 server on http://{args.host}:{srv.server_address[1]}/  (database: {args.db})', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()

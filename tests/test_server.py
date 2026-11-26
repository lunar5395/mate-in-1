"""Tests for server.py (standard library only).

    python3 -m unittest discover -s tests -v
"""
import base64
import hashlib
import http.client
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402

INDEX = os.path.join(ROOT, 'index.html')


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, 'test.sqlite3')
        cls.app = server.App(INDEX, cls.db_path)
        cls.app.signup_ip = server.RateLimiter(10_000, 3600)     # the rate-limit test installs its own
        cls.app.login_ip = server.RateLimiter(10_000, 900)
        cls.srv = server.make_server('127.0.0.1', 0, cls.app, quiet=True)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.puzzles = cls.app.game.puzzles
        cls.ids = sorted(cls.puzzles)
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    # -- helpers --------------------------------------------------------------
    def req(self, method, path, body=None, cookie=None, headers=None, raw=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        h = {}
        if method == 'POST':
            h.update({'Content-Type': 'application/json', 'X-Mate-In-1': '1'})
        if cookie:
            h['Cookie'] = f'{server.SESSION_COOKIE}={cookie}'
        h.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else (b'{}' if method == 'POST' else None))
        conn.request(method, path, body=data, headers=h)
        res = conn.getresponse()
        text = res.read()
        conn.close()
        try:
            payload = json.loads(text)
        except ValueError:
            payload = text
        return res.status, payload, res

    def cookie_from(self, res):
        sc = res.getheader('Set-Cookie') or ''
        m = re.match(rf'{server.SESSION_COOKIE}=([^;]*)', sc)
        return m.group(1) if m else None

    def new_user(self, prefix='user'):
        type(self).n += 1
        name = f'{prefix}{self.n}'
        status, data, res = self.req('POST', '/api/register', {'username': name, 'password': 'correct horse'})
        self.assertEqual(status, 201, data)
        return name, self.cookie_from(res)

    def ta_run(self, solved, errors=0, ms=2000, client=None, end=None):
        """A Time Attack run: `solved` puzzles, then an unsolved one."""
        attempts = [{'id': self.ids[i], 'm': False, 'ok': True, 'wrong': 0, 'ms': ms} for i in range(solved)]
        last = {'id': self.ids[solved], 'm': True, 'ok': False, 'wrong': errors, 'ms': 500}
        attempts.append(last)
        type(self).n += 1
        return {'clientId': client or f'run{self.n:08d}', 'mode': 'timeAttack',
                'endReason': end or ('errors' if errors == 3 else 'time'), 'attempts': attempts}

    def sprint_run(self, ms_each, errors=0, client=None):
        attempts = [{'id': self.ids[i], 'm': False, 'ok': True, 'wrong': 0, 'ms': ms_each} for i in range(10)]
        if errors:
            attempts[0]['wrong'] = errors
        type(self).n += 1
        return {'clientId': client or f'spr{self.n:08d}', 'mode': 'sprint', 'endReason': 'complete', 'attempts': attempts}

    # -- static ---------------------------------------------------------------
    def test_index_is_served_with_a_hash_based_csp(self):
        status, body, res = self.req('GET', '/')
        self.assertEqual(status, 200)
        csp = res.getheader('Content-Security-Policy')
        html = body.decode() if isinstance(body, bytes) else body
        for script in re.findall(r'<script\b[^>]*>(.*?)</script>', html, re.S):
            digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
            self.assertIn(f"'sha256-{digest}'", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn('unsafe-eval', csp)
        self.assertEqual(res.getheader('X-Content-Type-Options'), 'nosniff')

    def test_only_the_game_and_the_api_are_served(self):
        for path in ('/server.py', '/data/mate-in-1.sqlite3', '/../server.py', '/tests/test_server.py', '/README.md'):
            self.assertEqual(self.req('GET', path)[0], 404, path)
        self.assertEqual(self.req('GET', '/api/login')[0], 405)

    # -- accounts -------------------------------------------------------------
    def test_me_as_guest(self):
        status, data, _ = self.req('GET', '/api/me')
        self.assertEqual((status, data['service'], data['user']), (200, 'mate-in-1', None))

    def test_register_validates_input(self):
        bad = [
            ({'username': 'ab', 'password': 'longenough'}, 'Usernames'),
            ({'username': 'has space', 'password': 'longenough'}, 'Usernames'),
            ({'username': '<script>', 'password': 'longenough'}, 'Usernames'),
            ({'username': 'shortpw', 'password': 'short'}, 'password'),
            ({'username': 'samesame', 'password': 'SameSame'}, 'username'),
            ({'username': 'x' * 21, 'password': 'longenough'}, 'Usernames'),
            ({'username': 'nopw'}, 'username and password'),
            ([], 'username and password'),
        ]
        for body, msg in bad:
            status, data, _ = self.req('POST', '/api/register', body)
            self.assertEqual(status, 400, body)
            self.assertIn(msg, data['error'])

    def test_register_sets_a_safe_session_cookie_and_names_are_unique(self):
        status, data, res = self.req('POST', '/api/register', {'username': 'Carol', 'password': 'correct horse'})
        self.assertEqual(status, 201)
        sc = res.getheader('Set-Cookie')
        for attr in ('HttpOnly', 'SameSite=Strict', 'Path=/'):
            self.assertIn(attr, sc)
        token = self.cookie_from(res)
        self.assertGreaterEqual(len(token), 40)
        status, data, _ = self.req('GET', '/api/me', cookie=token)
        self.assertEqual(data['user']['username'], 'Carol')
        status, data, _ = self.req('POST', '/api/register', {'username': 'carol', 'password': 'other password'})
        self.assertEqual(status, 409)

    def test_passwords_and_tokens_are_stored_hashed(self):
        status, data, res = self.req('POST', '/api/register', {'username': 'hashme', 'password': 'my secret pass'})
        token = self.cookie_from(res)
        with sqlite3.connect(self.db_path) as c:
            pw = c.execute("SELECT pw_hash FROM users WHERE username='hashme'").fetchone()[0]
            tokens = [r[0] for r in c.execute('SELECT token_hash FROM sessions')]
        self.assertTrue(pw.startswith('scrypt$'))
        self.assertNotIn('my secret pass', pw)
        self.assertNotIn(token, tokens)
        self.assertIn(hashlib.sha256(token.encode()).hexdigest(), tokens)

    def test_login_logout(self):
        name, _ = self.new_user()
        self.assertEqual(self.req('POST', '/api/login', {'username': name, 'password': 'wrong one!'})[0], 401)
        self.assertEqual(self.req('POST', '/api/login', {'username': 'nobody-here', 'password': 'whatever1'})[0], 401)
        status, data, res = self.req('POST', '/api/login', {'username': name.upper(), 'password': 'correct horse'})
        self.assertEqual(status, 200)
        self.assertEqual(data['user']['username'], name)        # canonical spelling
        token = self.cookie_from(res)
        self.assertEqual(self.req('GET', '/api/me', cookie=token)[1]['user']['username'], name)
        status, _, res = self.req('POST', '/api/logout', cookie=token)
        self.assertIn('Max-Age=0', res.getheader('Set-Cookie'))
        self.assertIsNone(self.req('GET', '/api/me', cookie=token)[1]['user'])

    def test_failed_logins_are_rate_limited(self):
        name, _ = self.new_user('limited')
        for _ in range(10):
            self.assertEqual(self.req('POST', '/api/login', {'username': name, 'password': 'bad guess'})[0], 401)
        status, data, res = self.req('POST', '/api/login', {'username': name, 'password': 'correct horse'})
        self.assertEqual(status, 429)                            # even the right password waits
        self.assertGreater(int(res.getheader('Retry-After')), 0)

    def test_signups_are_rate_limited_per_ip(self):
        saved = self.app.signup_ip
        self.app.signup_ip = server.RateLimiter(2, 3600)
        try:
            codes = [self.req('POST', '/api/register', {'username': f'flood{i}', 'password': 'correct horse'})[0] for i in range(3)]
            self.assertEqual(codes, [201, 201, 429])
        finally:
            self.app.signup_ip = saved

    def test_change_password_signs_out_other_sessions(self):
        name, token1 = self.new_user()
        token2 = self.cookie_from(self.req('POST', '/api/login', {'username': name, 'password': 'correct horse'})[2])
        self.assertEqual(self.req('POST', '/api/password', {'current': 'nope nope', 'new': 'brand new pw'}, cookie=token1)[0], 403)
        self.assertEqual(self.req('POST', '/api/password', {'current': 'correct horse', 'new': 'short'}, cookie=token1)[0], 400)
        status, _, res = self.req('POST', '/api/password', {'current': 'correct horse', 'new': 'brand new pw'}, cookie=token1)
        self.assertEqual(status, 200)
        token3 = self.cookie_from(res)
        self.assertIsNone(self.req('GET', '/api/me', cookie=token1)[1]['user'])
        self.assertIsNone(self.req('GET', '/api/me', cookie=token2)[1]['user'])
        self.assertEqual(self.req('GET', '/api/me', cookie=token3)[1]['user']['username'], name)
        self.assertEqual(self.req('POST', '/api/login', {'username': name, 'password': 'brand new pw'})[0], 200)

    def test_delete_account_removes_everything(self):
        name, token = self.new_user('leaver')
        self.assertEqual(self.req('POST', '/api/runs', self.ta_run(40), cookie=token)[0], 200)
        self.assertEqual(self.req('POST', '/api/account/delete', {'password': 'wrong pw!'}, cookie=token)[0], 403)
        self.assertEqual(self.req('POST', '/api/account/delete', {'password': 'correct horse'}, cookie=token)[0], 200)
        self.assertIsNone(self.req('GET', '/api/me', cookie=token)[1]['user'])
        board = self.req('GET', '/api/leaderboard?mode=timeAttack')[1]
        self.assertNotIn(name, [r['username'] for r in board['rows']])
        self.assertEqual(self.req('POST', '/api/login', {'username': name, 'password': 'correct horse'})[0], 401)
        with sqlite3.connect(self.db_path) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM attempts a LEFT JOIN runs r ON r.id=a.run_id WHERE r.id IS NULL").fetchone()[0], 0)

    # -- CSRF and request hygiene ------------------------------------------------
    def test_state_changes_need_the_header_same_origin_and_json(self):
        name, token = self.new_user()
        run = self.ta_run(1)
        self.assertEqual(self.req('POST', '/api/runs', run, cookie=token, headers={'X-Mate-In-1': ''})[0], 403)
        self.assertEqual(self.req('POST', '/api/runs', run, cookie=token, headers={'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(self.req('POST', '/api/runs', run, cookie=token, headers={'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.req('POST', '/api/runs', cookie=token, raw=b'x' * (server.MAX_BODY + 1))[0], 413)
        self.assertEqual(self.req('POST', '/api/runs', cookie=token, raw=b'{not json')[0], 400)
        same = f'http://127.0.0.1:{self.port}'
        self.assertEqual(self.req('POST', '/api/runs', run, cookie=token, headers={'Origin': same})[0], 200)

    def test_runs_need_a_session(self):
        self.assertEqual(self.req('POST', '/api/runs', self.ta_run(3))[0], 401)
        self.assertEqual(self.req('GET', '/api/stats')[0], 401)
        self.assertEqual(self.req('GET', '/api/me', cookie='forged-token-value')[1]['user'], None)

    # -- runs, leaderboard, stats -------------------------------------------------
    def test_run_scoring_best_rank_and_duplicates(self):
        name, token = self.new_user()
        status, data, _ = self.req('POST', '/api/runs', self.ta_run(5, client='same-run-1'), cookie=token)
        self.assertEqual(status, 200, data)
        self.assertTrue(data['newBest'])
        self.assertEqual(data['run']['solved'], 5)
        self.assertEqual(data['bests']['timeAttack'], 5)
        self.assertIn('first_mate', [a['key'] for a in data['achievements']])
        again = self.req('POST', '/api/runs', self.ta_run(5, client='same-run-1'), cookie=token)[1]
        self.assertTrue(again['duplicate'])
        self.assertFalse(again['newBest'])
        self.assertEqual(again['achievements'], [])
        lower = self.req('POST', '/api/runs', self.ta_run(3), cookie=token)[1]
        self.assertFalse(lower['newBest'])
        stats = self.req('GET', '/api/stats', cookie=token)[1]
        self.assertEqual(stats['modes']['timeAttack']['runs'], 2)           # the duplicate counted once
        self.assertEqual(stats['totals']['solved'], 8)

    def test_invalid_runs_are_rejected(self):
        name, token = self.new_user()
        good = self.ta_run(3)
        cases = {
            'unknown mode': {**good, 'mode': 'zen'},
            'unknown puzzle': {**good, 'attempts': [{**good['attempts'][0], 'id': 999999}] + good['attempts'][1:]},
            'unsolved in the middle': {**good, 'attempts': [{**good['attempts'][0], 'ok': False}] + good['attempts'][1:]},
            'errors without errors end': self.ta_run(3, errors=3, end='time'),
            'errors end without 3 errors': self.ta_run(3, errors=1, end='errors'),
            'over the time limit': self.ta_run(3, ms=60_000),
            'string time': {**good, 'attempts': [{**good['attempts'][0], 'ms': '100'}] + good['attempts'][1:]},
            'bool as number': {**good, 'attempts': [{**good['attempts'][0], 'id': True}] + good['attempts'][1:]},
            'complete Sprint with 9': {**self.sprint_run(1000), 'attempts': self.sprint_run(1000)['attempts'][:9]},
            'complete in Time Attack': {**good, 'endReason': 'complete'},
            'no client id': {k: v for k, v in good.items() if k != 'clientId'},
            'too many attempts': {**good, 'attempts': good['attempts'] * 200},
        }
        for name_, run in cases.items():
            status, data, _ = self.req('POST', '/api/runs', run, cookie=token)
            self.assertEqual(status, 400, f'{name_}: {data}')

    def test_leaderboards_rank_and_break_ties_by_time(self):
        a, ta = self.new_user('alpha')
        b, tb = self.new_user('bravo')
        c, tc = self.new_user('charlie')
        self.req('POST', '/api/runs', self.ta_run(60, ms=1000), cookie=ta)
        self.req('POST', '/api/runs', self.ta_run(61, ms=1000), cookie=tb)
        self.req('POST', '/api/runs', self.ta_run(60, ms=1000), cookie=tc)      # ties alpha, later
        rows = self.req('GET', '/api/leaderboard?mode=timeAttack', cookie=tc)[1]['rows']
        order = [r['username'] for r in rows if r['username'] in (a, b, c)]
        self.assertEqual(order, [b, a, c])
        me = [r for r in rows if r['me']]
        self.assertEqual([r['username'] for r in me], [c])
        self.assertNotIn('uid', rows[0])
        # Sprint: lower is better, unfinished never counts as a best.
        self.req('POST', '/api/runs', self.sprint_run(1500), cookie=ta)                 # 15.0 s
        self.req('POST', '/api/runs', self.sprint_run(1000, errors=1), cookie=tb)       # 10 s + 5 s = 15.0 s, later
        dnf = self.sprint_run(1000)
        dnf['attempts'] = dnf['attempts'][:4] + [{**dnf['attempts'][4], 'ok': False, 'wrong': 3}]
        dnf['endReason'] = 'errors'
        self.assertEqual(self.req('POST', '/api/runs', dnf, cookie=tc)[0], 200)
        sp = self.req('GET', '/api/leaderboard?mode=sprint')[1]['rows']
        order = [(r['username'], r['best']) for r in sp if r['username'] in (a, b, c)]
        self.assertEqual(order, [(a, 15000), (b, 15000)])
        self.assertEqual(self.req('GET', '/api/leaderboard?mode=nope')[0], 400)

    def test_stats_and_achievements(self):
        name, token = self.new_user()
        hard = [pid for pid in self.ids if self.puzzles[pid]['difficulty'] == 3][:12]
        attempts = [{'id': pid, 'm': False, 'ok': True, 'wrong': 0, 'ms': 2000} for pid in hard]
        attempts.append({'id': self.ids[0], 'm': False, 'ok': False, 'wrong': 0, 'ms': 300})
        data = self.req('POST', '/api/runs', {'clientId': 'hard-run-01', 'mode': 'timeAttack', 'endReason': 'time', 'attempts': attempts}, cookie=token)[1]
        keys = {a['key'] for a in data['achievements']}
        self.assertTrue({'first_mate', 'ta_10', 'quick_hard'} <= keys, keys)
        data = self.req('POST', '/api/runs', self.sprint_run(2500), cookie=token)[1]     # 25 s, no errors
        self.assertTrue({'sprint_done', 'sprint_60', 'sprint_30', 'flawless_sprint'} <= {a['key'] for a in data['achievements']})
        s = self.req('GET', '/api/stats', cookie=token)[1]
        t = s['totals']
        self.assertEqual((t['runs'], t['solved'], t['attempts'], t['wrong']), (2, 22, 23, 0))
        self.assertEqual(t['accuracy'], 100)
        self.assertEqual(t['bestStreak'], 12)
        hard_row = next(d for d in s['difficulty'] if d['level'] == 3)
        self.assertEqual((hard_row['attempts'], hard_row['solved'], hard_row['avgMs']), (12, 12, 2000))
        self.assertEqual(s['modes']['sprint']['best'], 25000)
        self.assertEqual([p['value'] for p in s['progress']['timeAttack']], [12])
        self.assertEqual(len(s['recent']), 2)
        ach = {a['key']: a for a in s['achievements']}
        self.assertEqual(ach['solved_100']['progress'], [22, 100])
        self.assertIsNotNone(ach['ta_10']['earnedAt'])
        self.assertIsNone(ach['ta_20']['earnedAt'])


class ResetPasswordTest(unittest.TestCase):
    def test_admin_reset(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, 'r.sqlite3')
            server.DB(db)
            with sqlite3.connect(db) as c:
                c.execute("INSERT INTO users (username, pw_hash, created) VALUES ('Dana', ?, 0)", (server.hash_password('old password'),))
                c.execute("INSERT INTO sessions VALUES ('abc', 1, 0, 99999999999999)")
            with mock.patch('getpass.getpass', side_effect=['new password 9', 'new password 9']):
                self.assertEqual(server.reset_password(db, 'dana'), 0)
            with sqlite3.connect(db) as c:
                h = c.execute('SELECT pw_hash FROM users').fetchone()[0]
                self.assertEqual(c.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
            self.assertTrue(server.verify_password('new password 9', h))
            with mock.patch('getpass.getpass', side_effect=['a', 'b']):
                self.assertEqual(server.reset_password(db, 'dana'), 1)
            self.assertEqual(server.reset_password(db, 'nobody'), 1)


class ScoreRunTest(unittest.TestCase):
    cfg = {'timeLimitMs': 120_000, 'sprintCount': 10, 'sprintPenaltyMs': 5_000, 'maxErrors': 3}
    puzzles = {i: {'difficulty': 2, 'theme': ''} for i in range(1, 20)}

    def test_sprint_score_includes_penalties_and_streak_resets(self):
        attempts = [{'id': i, 'm': False, 'ok': True, 'wrong': 0, 'ms': 1000} for i in range(1, 11)]
        attempts[4]['wrong'] = 2
        r = server.score_run({'mode': 'sprint', 'endReason': 'complete', 'attempts': attempts}, self.puzzles, self.cfg)
        self.assertEqual((r['solved'], r['errors'], r['scoreMs'], r['finished']), (10, 2, 20_000, True))
        self.assertEqual(r['bestStreak'], 6)          # puzzles 5..10 after the wrong moves on 5

    def test_unfinished_sprint_has_no_score(self):
        attempts = [{'id': 1, 'm': False, 'ok': True, 'wrong': 0, 'ms': 1000}, {'id': 2, 'm': True, 'ok': False, 'wrong': 3, 'ms': 900}]
        r = server.score_run({'mode': 'sprint', 'endReason': 'errors', 'attempts': attempts}, self.puzzles, self.cfg)
        self.assertEqual((r['finished'], r['scoreMs'], r['solved']), (False, None, 1))

    def test_sprint_penalties_count_toward_the_time_limit(self):
        attempts = [{'id': i, 'm': False, 'ok': True, 'wrong': 0, 'ms': 11_000} for i in range(1, 11)]
        attempts[0]['wrong'] = 2                       # 110 s + 10 s = 120 s: allowed (with slack)
        server.score_run({'mode': 'sprint', 'endReason': 'complete', 'attempts': attempts}, self.puzzles, self.cfg)
        attempts[0]['ms'] = 15_000                     # 114 s + 10 s: over
        with self.assertRaises(server.BadRun):
            server.score_run({'mode': 'sprint', 'endReason': 'complete', 'attempts': attempts}, self.puzzles, self.cfg)

    def test_password_hashing(self):
        h = server.hash_password('hunter22!')
        self.assertTrue(server.verify_password('hunter22!', h))
        self.assertFalse(server.verify_password('hunter22?', h))
        self.assertFalse(server.verify_password('x', 'garbage'))
        self.assertNotEqual(h, server.hash_password('hunter22!'))     # salted


if __name__ == '__main__':
    unittest.main()

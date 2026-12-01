import base64
import hashlib
import hmac
import json
import os
import random
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from flask import Flask, abort, jsonify, redirect, render_template, request, session
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token

from lesson import NOTES, WORDS

app = Flask(__name__, template_folder='.')
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('HTTPS', '1') == '1',
    MAX_CONTENT_LENGTH=4096,
)
DATABASE = os.environ.get('DB_PATH', 'learning.db')
STAGES = {'listen': '聽力', 'speak': '口說', 'read': '閱讀', 'write': '書寫'}
TEACHER_EMAIL = os.environ.get('TEACHER_EMAIL', '').strip().casefold()
TIME_LIMIT_MS = 8000
QUESTIONS_PER_STAGE = 10
TOTAL_QUESTIONS = len(STAGES) * QUESTIONS_PER_STAGE


@contextmanager
def database():
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, seat INTEGER,
                started TEXT DEFAULT CURRENT_TIMESTAMP, questions TEXT,
                answers TEXT DEFAULT '{}', finished TEXT
            )
        ''')
        connection.execute('CREATE INDEX IF NOT EXISTS runs_seat ON runs (seat)')
        with connection:
            yield connection
    finally:
        connection.close()


@app.after_request
def response_headers(response):
    response.headers.update({
        'X-Robots-Tag': 'noindex, nofollow',
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'same-origin',
        'X-Frame-Options': 'DENY',
    })
    return response


@app.get('/')
def home():
    return render_template('index.html', words=WORDS, notes=NOTES, stages=STAGES,
                           time_limit=TIME_LIMIT_MS, questions_per_stage=QUESTIONS_PER_STAGE)


@app.get('/robots.txt')
def robots():
    return 'User-agent: *\nDisallow: /\n', 200, {'Content-Type': 'text/plain'}


@app.get('/words')
def vocabulary():
    return jsonify([word[:3] for word in WORDS])


@app.post('/login')
def login():
    payload = request.get_json()
    seat = payload.get('seat') if isinstance(payload, dict) else None
    if type(seat) is not int or not 1 <= seat <= 12:
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        previous = connection.execute(
            'SELECT questions FROM runs WHERE seat=? ORDER BY rowid DESC LIMIT 1', (seat,)
        ).fetchone()
        previous_questions = json.loads(previous['questions']) if previous else {}
        questions = {}
        for stage in STAGES:
            used = {question['i'] for question in previous_questions.get(stage, [])}
            pool = [index for index in range(len(WORDS)) if index not in used]
            questions[stage] = []
            for index in random.sample(pool, QUESTIONS_PER_STAGE):
                question = {'i': index}
                if stage in ('listen', 'read'):
                    meaning = WORDS[index][1]
                    distractors = sorted({word[1] for word in WORDS if word[1] != meaning})
                    options = random.sample(distractors, 3) + [meaning]
                    random.shuffle(options)
                    question['options'] = options
                questions[stage].append(question)
        run_id = secrets.token_urlsafe(24)
        connection.execute(
            'INSERT INTO runs(id,seat,questions) VALUES(?,?,?)',
            (run_id, seat, json.dumps(questions, ensure_ascii=False)),
        )
    return jsonify(seat=seat, run_id=run_id, questions=questions)


def normalize(value):
    return ' '.join(''.join(
        char for char in unicodedata.normalize('NFKC', value).casefold()
        if char.isalnum() or char.isspace()
    ).split())


@app.post('/answer')
def answer():
    payload = request.get_json()
    if not isinstance(payload, dict):
        abort(400)
    stage, number = payload.get('kind'), payload.get('n')
    elapsed = payload.get('elapsed_ms')
    value = payload.get('value')
    run_id = payload.get('run_id')
    if (not isinstance(stage, str) or stage not in STAGES
            or type(number) is not int or not 0 <= number < QUESTIONS_PER_STAGE
            or type(elapsed) is not int or not 0 <= elapsed <= TIME_LIMIT_MS
            or not isinstance(value, str)
            or not isinstance(run_id, str) or len(run_id) != 32):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        run = connection.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not run:
            abort(401)
        answers = json.loads(run['answers'])
        key = f'{stage}-{number}'
        if key in answers:
            return jsonify(answers[key])

        index = json.loads(run['questions'])[stage][number]['i']
        word, meaning, _, _ = WORDS[index]
        expected = meaning if stage in ('listen', 'read') else word
        timeout = elapsed >= TIME_LIMIT_MS or payload.get('timeout') is True
        unavailable = not timeout and stage == 'speak' and payload.get('unavailable') is True
        value = '' if timeout or unavailable else value.strip()[:150]
        accepted = {normalize(expected)}
        if expected == 'everyone':
            accepted.add('everybody')
        if stage == 'speak':
            accepted |= {' '.join(spelling) for spelling in accepted if spelling in ('am', 'pm')}
        result = {
            'correct': not timeout and not unavailable and normalize(value) in accepted,
            'value': value,
            'expected': expected,
            'elapsed_ms': elapsed,
            'timeout': timeout,
            'unavailable': unavailable,
        }
        answers[key] = result
        connection.execute(
            'UPDATE runs SET answers=?, finished=CASE WHEN ?=? THEN CURRENT_TIMESTAMP ELSE finished END WHERE id=?',
            (json.dumps(answers, ensure_ascii=False), len(answers), TOTAL_QUESTIONS, run['id']),
        )
    return jsonify(result)


def google_config():
    return tuple(os.environ.get(key) for key in (
        'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'GOOGLE_REDIRECT_URI',
    ))


@app.get('/auth/google')
def sign_in():
    client_id, client_secret, callback = google_config()
    if not TEACHER_EMAIL or not all((client_id, client_secret, callback)):
        return redirect('/admin')
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    session['google_flow'] = {'state': state, 'nonce': nonce, 'verifier': verifier, 'at': time.time()}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    return redirect('https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
        'client_id': client_id, 'redirect_uri': callback, 'response_type': 'code',
        'scope': 'openid email', 'state': state, 'nonce': nonce,
        'code_challenge': challenge, 'code_challenge_method': 'S256',
        'prompt': 'select_account',
    }))


@app.get('/auth/google/callback')
def sign_in_callback():
    flow = session.pop('google_flow', None)
    state = request.args.get('state', '')
    code = request.args.get('code')
    if (not flow or not code or not state.isascii()
            or time.time() - flow['at'] > 600 or not hmac.compare_digest(state, flow['state'])):
        return render_template('admin.html', auth_error='登入已取消或驗證逾時，請重新登入。', configured=True), 400
    client_id, client_secret, callback = google_config()
    try:
        response = requests.post('https://oauth2.googleapis.com/token', data={
            'client_id': client_id, 'client_secret': client_secret,
            'code': code, 'grant_type': 'authorization_code', 'redirect_uri': callback,
            'code_verifier': flow['verifier'],
        }, timeout=10)
        response.raise_for_status()
        identity = id_token.verify_oauth2_token(response.json()['id_token'], GoogleRequest(), client_id)
    except (requests.RequestException, GoogleAuthError, ValueError, KeyError):
        return render_template('admin.html', auth_error='Google 登入失敗，請重新登入。', configured=True), 400

    email = str(identity.get('email', '')).casefold()
    nonce = identity.get('nonce')
    if (not TEACHER_EMAIL or not isinstance(nonce, str) or not nonce.isascii()
            or not hmac.compare_digest(nonce, flow['nonce'])
            or identity.get('email_verified') is not True or email != TEACHER_EMAIL
            or not identity.get('sub')):
        return render_template('admin.html', auth_error='這個 Google 帳號沒有教師後台權限。', configured=True), 403

    session['teacher'] = {'email': email, 'expires': time.time() + 8 * 60 * 60}
    return redirect('/admin')


def taipei_time(value):
    if not value:
        return ''
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).astimezone(
        ZoneInfo('Asia/Taipei')
    ).strftime('%m/%d %H:%M')


@app.get('/admin')
def admin():
    teacher = session.get('teacher', {})
    if (not TEACHER_EMAIL or teacher.get('email') != TEACHER_EMAIL
            or teacher.get('expires', 0) <= time.time()):
        return render_template('admin.html', configured=bool(TEACHER_EMAIL and all(google_config()))), 401
    seat = request.args.get('seat', type=int)
    page = max(1, request.args.get('page', default=1, type=int))
    clause, parameters = ('WHERE seat=?', (seat,)) if seat in range(1, 13) else ('', ())
    with database() as connection:
        totals = {row['seat']: row['count'] for row in connection.execute(
            'SELECT seat, count(*) AS count FROM runs GROUP BY seat'
        )}
        records = connection.execute(
            f'SELECT * FROM runs {clause} ORDER BY rowid DESC LIMIT 26 OFFSET ?',
            (*parameters, (page - 1) * 25),
        ).fetchall()
    rows = []
    for record in records[:25]:
        answers = json.loads(record['answers'])
        groups = {stage: [answers[f'{stage}-{n}'] for n in range(QUESTIONS_PER_STAGE)
                          if f'{stage}-{n}' in answers] for stage in STAGES}
        rows.append({
            'seat': record['seat'], 'started': taipei_time(record['started']),
            'finished': taipei_time(record['finished']),
            'answered': len(answers), 'groups': groups,
            'scores': {stage: sum(bool(item['correct']) for item in items) for stage, items in groups.items()},
            'timeouts': sum(bool(item.get('timeout')) for item in answers.values()),
        })
    return render_template('admin.html', rows=rows, stages=STAGES, totals=totals,
                           seat=seat, page=page, has_next=len(records) > 25)


@app.post('/logout')
def logout():
    session.pop('teacher', None)
    session.pop('google_flow', None)
    return redirect('/admin')


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))

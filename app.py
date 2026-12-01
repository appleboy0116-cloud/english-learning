import hmac
import json
import os
import random
import secrets
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import Flask, abort, jsonify, render_template, request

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
TEACHER_CHATGPT_URL = os.environ.get('TEACHER_CHATGPT_URL', '')
TEACHER_PROXY_TOKEN = os.environ.get('TEACHER_PROXY_TOKEN', '')
STUDENT_SITE_URL = 'https://english-learning-production-9b1ae295.up.railway.app'
STUDENT_SEAT_LIMIT = 12
TEACHER_TEST_SEAT = STUDENT_SEAT_LIMIT + 1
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
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_resets (
                id INTEGER PRIMARY KEY,
                through_run INTEGER NOT NULL
            )
        ''')
        with connection:
            yield connection
    finally:
        connection.close()


def practice_reset(connection):
    row = connection.execute(
        'SELECT id, through_run FROM practice_resets ORDER BY id DESC LIMIT 1'
    ).fetchone()
    return (row['id'], row['through_run']) if row else (0, 0)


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
                           time_limit=TIME_LIMIT_MS, questions_per_stage=QUESTIONS_PER_STAGE,
                           student_seat_limit=STUDENT_SEAT_LIMIT, teacher_test_seat=TEACHER_TEST_SEAT)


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
    if type(seat) is not int or not 1 <= seat <= TEACHER_TEST_SEAT:
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        _, cutoff = practice_reset(connection)
        if seat == TEACHER_TEST_SEAT:
            cutoff = 0
        previous = connection.execute(
            'SELECT questions FROM runs WHERE seat=? AND rowid>? ORDER BY rowid DESC LIMIT 1',
            (seat, cutoff),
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
        run = connection.execute('SELECT rowid, * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not run:
            abort(401)
        _, cutoff = practice_reset(connection)
        if run['seat'] != TEACHER_TEST_SEAT and run['rowid'] <= cutoff:
            return jsonify(error='practice_reset'), 410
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


@app.get('/admin')
def admin():
    return render_template('admin.html', chatgpt_url=TEACHER_CHATGPT_URL)


def taipei_time(value):
    if not value:
        return ''
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).astimezone(
        ZoneInfo('Asia/Taipei')
    ).strftime('%m/%d %H:%M')


def require_teacher_proxy():
    supplied = request.headers.get('Authorization', '').encode('utf-8')
    expected = f'Bearer {TEACHER_PROXY_TOKEN}'.encode('utf-8')
    if not TEACHER_PROXY_TOKEN or not hmac.compare_digest(supplied, expected):
        abort(401)


@app.get('/internal/teacher/records')
def teacher_records():
    require_teacher_proxy()
    seat = request.args.get('seat', type=int)
    page = min(1_000_000, max(1, request.args.get('page', default=1, type=int)))
    clause, parameters = ('AND seat=?', (seat,)) if seat in range(1, STUDENT_SEAT_LIMIT + 1) else ('', ())
    with database() as connection:
        connection.execute('BEGIN')
        _, cutoff = practice_reset(connection)
        totals = {row['seat']: row['count'] for row in connection.execute(
            'SELECT seat, count(*) AS count FROM runs WHERE rowid>? AND seat BETWEEN 1 AND ? GROUP BY seat',
            (cutoff, STUDENT_SEAT_LIMIT),
        )}
        records = connection.execute(
            f'SELECT * FROM runs WHERE rowid>? AND seat BETWEEN 1 AND ? {clause} ORDER BY rowid DESC LIMIT 26 OFFSET ?',
            (cutoff, STUDENT_SEAT_LIMIT, *parameters, (page - 1) * 25),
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
                           seat=seat, page=page, has_next=len(records) > 25,
                           student_url=STUDENT_SITE_URL)


@app.route('/internal/teacher/records/reset', methods=['GET', 'POST'])
def reset_teacher_records():
    require_teacher_proxy()
    submitting = request.method == 'POST'
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE' if submitting else 'BEGIN')
        reset_id, cutoff = practice_reset(connection)
        if submitting and request.form.get('confirm') == 'yes':
            if request.form.get('reset_id') != str(reset_id):
                return render_template('admin.html', student_url=STUDENT_SITE_URL,
                                       reset_notice='這次重置已經處理。'), 409
            connection.execute(
                'INSERT INTO practice_resets(through_run) '
                'SELECT COALESCE(MAX(rowid), 0) FROM runs WHERE seat BETWEEN 1 AND ?',
                (STUDENT_SEAT_LIMIT,),
            )
            return render_template('admin.html', student_url=STUDENT_SITE_URL,
                                   reset_notice='所有練習已重置。')
        count = connection.execute(
            'SELECT COUNT(*) FROM runs WHERE rowid>? AND seat BETWEEN 1 AND ?',
            (cutoff, STUDENT_SEAT_LIMIT),
        ).fetchone()[0]
    return render_template('admin.html', student_url=STUDENT_SITE_URL, reset_id=reset_id,
                           reset_count=count, reset_needs_confirmation=submitting)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))

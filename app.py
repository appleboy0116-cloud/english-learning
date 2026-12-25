import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from io import BytesIO
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for, send_file

from lesson import NOTES, WORDS
from lesson6 import NOTES as NOTES6, WORDS as WORDS6
from mixed_exam import (
    EXAM_SECONDS, EXAM_SIZE, RANDOM_SIZE, SKILLS as STAGES, answer_exam_question,
    exam_details, make_exam, public_question,
)
from sentence_scores import DURATION_SECONDS, QUESTION_COUNT, STAGE_NAMES, grade_sentence_round
import rewards
import number_practice
import treasure_records
from weekly import (LEADERBOARD_RATE, MIN_ANSWERS, REVIEW_RATE, STRONG_RATE, friday_of,
                    selected_week, week_report, weekly_leaderboard)

app = Flask(__name__, template_folder='.')
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('HTTPS', '1') == '1',
    MAX_CONTENT_LENGTH=4096,
)
DATABASE = os.environ.get('DB_PATH', 'learning.db')
TEACHER_CHATGPT_URL = os.environ.get('TEACHER_CHATGPT_URL', '')
TEACHER_PROXY_TOKEN = os.environ.get('TEACHER_PROXY_TOKEN', '')
STUDENT_SITE_URL = 'https://english-learning-production-9b1ae295.up.railway.app'
STUDENT_SEAT_LIMIT = 12
TEACHER_TEST_SEAT = STUDENT_SEAT_LIMIT + 1
STAGE_TIME_LIMITS_MS = {'listen': 8000, 'speak': 8000, 'read': 10000, 'write': 15000}
QUESTIONS_PER_STAGE = 10
LESSON_BANKS = {5: (WORDS, NOTES), 6: (WORDS6, NOTES6)}
VOCABULARY_TERMS = {lesson: tuple(entry[0] for entry in (*words, *notes))
                    for lesson, (words, notes) in LESSON_BANKS.items()}
TOTAL_QUESTIONS = len(STAGES) * QUESTIONS_PER_STAGE
PRACTICE_IDLE_SECONDS = 180
TAIPEI = ZoneInfo('Asia/Taipei')


@contextmanager
def database():
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, seat INTEGER,
                started TEXT DEFAULT CURRENT_TIMESTAMP, questions TEXT,
                answers TEXT DEFAULT '{}', finished TEXT, lesson INTEGER NOT NULL DEFAULT 5
            )
        ''')
        # Existing deployments are Lesson 5; adding a default preserves all data.
        if 'lesson' not in {row['name'] for row in connection.execute('PRAGMA table_info(runs)')}:
            try:
                connection.execute('ALTER TABLE runs ADD COLUMN lesson INTEGER NOT NULL DEFAULT 5')
            except sqlite3.OperationalError as error:
                if 'duplicate column name' not in str(error):
                    raise
        connection.execute('CREATE INDEX IF NOT EXISTS runs_seat ON runs (seat)')
        connection.execute('CREATE INDEX IF NOT EXISTS runs_lesson_seat ON runs (lesson, seat)')
        connection.execute('''
            CREATE TABLE IF NOT EXISTS weekly_access_codes (
                seat INTEGER PRIMARY KEY,
                code TEXT NOT NULL UNIQUE
            )
        ''')
        connection.execute('''
            CREATE TABLE IF NOT EXISTS weekly_code_attempts (
                seat INTEGER PRIMARY KEY,
                window_started INTEGER NOT NULL,
                failures INTEGER NOT NULL
            )
        ''')
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_resets (
                id INTEGER PRIMARY KEY,
                through_run INTEGER NOT NULL
            )
        ''')
        connection.execute('''
            CREATE TABLE IF NOT EXISTS vocabulary_listens (
                reset_id INTEGER NOT NULL,
                seat INTEGER NOT NULL,
                lesson INTEGER NOT NULL,
                term TEXT NOT NULL,
                PRIMARY KEY (reset_id, seat, lesson, term)
            )
        ''')
        connection.execute('''
            CREATE TABLE IF NOT EXISTS teacher_login_tickets (
                nonce TEXT PRIMARY KEY,
                expires INTEGER NOT NULL
            )
        ''')
        connection.execute('''
            CREATE TABLE IF NOT EXISTS sentence_sessions (
                id TEXT PRIMARY KEY,
                seat INTEGER NOT NULL,
                reset_id INTEGER NOT NULL,
                started INTEGER NOT NULL,
                lesson INTEGER NOT NULL DEFAULT 5
            )
        ''')
        if 'lesson' not in {row['name'] for row in connection.execute('PRAGMA table_info(sentence_sessions)')}:
            try:
                connection.execute('ALTER TABLE sentence_sessions ADD COLUMN lesson INTEGER NOT NULL DEFAULT 5')
            except sqlite3.OperationalError as error:
                if 'duplicate column name' not in str(error):
                    raise
        connection.execute('''
            CREATE TABLE IF NOT EXISTS sentence_results (
                session_id TEXT NOT NULL,
                round_id TEXT NOT NULL,
                stage INTEGER NOT NULL,
                question_ids TEXT NOT NULL,
                answers TEXT NOT NULL,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (session_id, round_id)
            )
        ''')
        connection.execute(
            'CREATE INDEX IF NOT EXISTS sentence_sessions_reset_seat ON sentence_sessions(reset_id, seat)'
        )
        connection.execute('''
            CREATE TABLE IF NOT EXISTS mixed_exams (
                id TEXT PRIMARY KEY,
                seat INTEGER NOT NULL,
                reset_id INTEGER NOT NULL,
                deadline REAL NOT NULL,
                started TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                questions TEXT NOT NULL,
                answers TEXT NOT NULL DEFAULT '[]',
                lesson INTEGER NOT NULL DEFAULT 5
            )
        ''')
        if 'lesson' not in {row['name'] for row in connection.execute('PRAGMA table_info(mixed_exams)')}:
            try:
                connection.execute('ALTER TABLE mixed_exams ADD COLUMN lesson INTEGER NOT NULL DEFAULT 5')
            except sqlite3.OperationalError as error:
                if 'duplicate column name' not in str(error):
                    raise
        connection.execute(
            'CREATE INDEX IF NOT EXISTS mixed_exams_reset_seat ON mixed_exams(reset_id, seat)'
        )
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_activity (
                kind TEXT NOT NULL,
                attempt_id TEXT NOT NULL,
                last_answer INTEGER NOT NULL,
                PRIMARY KEY (kind, attempt_id)
            )
        ''')
        rewards.create_reward_tables(connection)
        number_practice.create_table(connection)
        treasure_records.create_tables(connection)
        with connection:
            yield connection
    finally:
        connection.close()


def practice_reset(connection):
    row = connection.execute(
        'SELECT id, through_run FROM practice_resets ORDER BY id DESC LIMIT 1'
    ).fetchone()
    return (row['id'], row['through_run']) if row else (0, 0)


def vocabulary_progress(connection, seat, lesson, reset_id):
    heard = {row['term'] for row in connection.execute(
        'SELECT term FROM vocabulary_listens WHERE reset_id=? AND seat=? AND lesson=?',
        (0 if seat == TEACHER_TEST_SEAT else reset_id, seat, lesson),
    )}
    return [index for index, term in enumerate(VOCABULARY_TERMS[lesson]) if term in heard]


def vocabulary_locked(connection, seat, lesson, reset_id):
    return len(vocabulary_progress(connection, seat, lesson, reset_id)) < len(VOCABULARY_TERMS[lesson])


def record_practice_activity(connection, kind, attempt_id, answered_at):
    connection.execute(
        'INSERT INTO practice_activity(kind, attempt_id, last_answer) VALUES (?,?,?) '
        'ON CONFLICT(kind, attempt_id) DO UPDATE SET '
        'last_answer=MAX(practice_activity.last_answer, excluded.last_answer)',
        (kind, attempt_id, answered_at),
    )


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


def current_leaderboard():
    now = time.time()
    friday = friday_of(datetime.fromtimestamp(now, TAIPEI).date())
    with database() as connection:
        connection.execute('BEGIN')
        rankings = weekly_leaderboard(connection, friday, TAIPEI, now,
                                      STUDENT_SEAT_LIMIT, QUESTIONS_PER_STAGE)
    next_friday = friday + timedelta(days=7)
    period = f'{friday:%Y/%m/%d} 00:00 ～ {next_friday:%Y/%m/%d} 00:00'
    return rankings, period


@app.get('/')
def home():
    rankings, period = current_leaderboard()
    return render_template('courses.html', rankings=rankings, leaderboard_period=period,
                           leaderboard_rate=LEADERBOARD_RATE,
                           student_seat_limit=STUDENT_SEAT_LIMIT,
                           parent_seat=request.args.get('parent_seat', type=int),
                           parent_error=request.args.get('parent_error'))


@app.get('/treasure')
def treasure_hunt():
    return app.send_static_file('classroom-treasure-hunt.html')


@app.get('/numbers')
def numbers_page(part=1):
    round_id = request.args.get('round')
    round_data, prompts, passes = None, [], 0
    remaining_ms, expired = 0, False
    if round_id:
        if not rewards.token(round_id):
            abort(404)
        with database() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('SELECT * FROM number_rounds WHERE id=?', (round_id,)).fetchone()
            now = time.time()
            round_data = number_practice.check_deadline(connection, row, now)
            if not round_data:
                abort(404)
            passes = number_practice.pass_count(connection, round_data['seat'])
        if part != number_practice.active_part(round_data):
            return redirect(number_round_url(round_data))
        questions = number_practice.round_questions(json.loads(round_data['questions']))
        finished = round_data['score'] is not None
        answers = json.loads(round_data['answers']) if finished else None
        if finished:
            expired = None in answers
        else:
            remaining_ms = math.ceil((round_data['deadline'] - now) * 1000)
        for index, (number, to_english) in enumerate(questions):
            if not finished and to_english != (part == 2):
                continue
            english = number_practice.english_number(number)
            prompt = dict(index=index, to_english=to_english,
                          text=number_practice.chinese_number(number) if to_english else english)
            if answers is not None:
                actual = answers[index]
                prompt.update(expected=english if to_english else number, actual=actual,
                              correct=number_practice.correct_answer(number, to_english, actual))
            prompts.append(prompt)
    elif part == 2:
        return redirect(url_for('numbers_page'))
    return render_template('numbers.html', round_data=round_data, prompts=prompts,
                           passes=passes, goal=number_practice.PASS_GOAL, size=number_practice.ROUND_SIZE,
                           per_direction=number_practice.QUESTIONS_PER_DIRECTION,
                           test_seat=TEACHER_TEST_SEAT, part=part, expired=expired,
                           round_minutes=number_practice.ROUND_SECONDS // 60, remaining_ms=remaining_ms,
                           refreshed=request.args.get('updated') == '1')


@app.get('/numbers/chinese-to-english')
def numbers_chinese_to_english():
    return numbers_page(part=2)


def number_round_url(row, **params):
    endpoint = 'numbers_chinese_to_english' if number_practice.active_part(row) == 2 else 'numbers_page'
    return url_for(endpoint, round=row['id'], **params)


@app.post('/numbers/start')
def start_numbers():
    seat = request.form.get('seat', type=int)
    if seat not in range(1, TEACHER_TEST_SEAT + 1):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        active = connection.execute(
            'SELECT * FROM number_rounds WHERE seat=? AND score IS NULL ORDER BY rowid DESC LIMIT 1',
            (seat,),
        ).fetchone()
        if active:
            active = number_practice.check_deadline(connection, active, time.time())
            return redirect(number_round_url(active), code=303)
        round_id = secrets.token_urlsafe(24)
        questions = number_practice.draw_questions(number_practice.latest_questions(connection, seat))
        connection.execute('INSERT INTO number_rounds(id,seat,questions,deadline) VALUES(?,?,?,?)',
                           (round_id, seat, json.dumps(questions), time.time() + number_practice.ROUND_SECONDS))
    return redirect(url_for('numbers_page', round=round_id), code=303)


@app.post('/numbers/submit')
def submit_numbers():
    round_id = request.form.get('round')
    if not rewards.token(round_id):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        current = connection.execute('SELECT * FROM number_rounds WHERE id=?', (round_id,)).fetchone()
        current = number_practice.check_deadline(connection, current, time.time())
        if not current:
            abort(404)
        if current['score'] is not None:
            return redirect(number_round_url(current), code=303)
        part = number_practice.active_part(current)
        if request.form.get('part') != str(part):
            return redirect(number_round_url(current, updated=1), code=303)
        questions = number_practice.round_questions(json.loads(current['questions']))
        answers = json.loads(current['answers']) if part == 2 else [None] * len(questions)
        for index, (_, to_english) in enumerate(questions):
            if to_english != (part == 2):
                continue
            value = unicodedata.normalize('NFKC', request.form.get(f'answer-{index}', '').strip())
            if not value or len(value) > 40:
                abort(400, description='請填寫每一題，答案最多 40 個字元。')
            answers[index] = value
        score = None
        if part == 2:
            score = number_practice.score_round(questions, answers)
        connection.execute('UPDATE number_rounds SET answers=?, score=? WHERE id=?',
                           (json.dumps(answers), score, round_id))
        current = connection.execute('SELECT * FROM number_rounds WHERE id=?', (round_id,)).fetchone()
    return redirect(number_round_url(current), code=303)


@app.get('/leaderboard/live')
def live_leaderboard():
    rankings, period = current_leaderboard()
    return jsonify(
        html=render_template('leaderboard_results.html', rankings=rankings),
        period=period,
    )


@app.get('/lesson/5')
def lesson_five():
    return render_template('index.html', lesson_number=5, words=WORDS, notes=NOTES, stages=STAGES,
                           stage_time_limits=STAGE_TIME_LIMITS_MS, questions_per_stage=QUESTIONS_PER_STAGE,
                           student_seat_limit=STUDENT_SEAT_LIMIT, teacher_test_seat=TEACHER_TEST_SEAT)


@app.get('/lesson/6')
def lesson_six():
    return render_template('index.html', lesson_number=6, words=WORDS6, notes=NOTES6, stages={**STAGES, 'write': '寫作'},
                           stage_time_limits=STAGE_TIME_LIMITS_MS, questions_per_stage=QUESTIONS_PER_STAGE,
                           student_seat_limit=STUDENT_SEAT_LIMIT, teacher_test_seat=TEACHER_TEST_SEAT)


@app.get('/lesson/6/audio/<int:index>.mp3')
def lesson_six_audio(index):
    return audio_clip('lesson6-audio', 'index.json', index)


@app.get('/lesson/<int:lesson>/examples/<int:index>.mp3')
def lesson_example_audio(lesson, index):
    if lesson not in LESSON_BANKS:
        abort(404)
    return audio_clip('example-audio', f'{lesson}.json', index)


def audio_clip(directory, manifest, index):
    root = Path(__file__).with_name('static') / directory
    clips = json.loads((root / manifest).read_text())
    if not 0 <= index < len(clips):
        abort(404)
    pack, offset, length = clips[index]
    with (root / pack).open('rb') as stream:
        stream.seek(offset)
        audio = stream.read(length)
    return send_file(BytesIO(audio), mimetype='audio/mpeg', conditional=True,
                     download_name=f'{index}.mp3', etag=False)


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
    lesson = payload.get('lesson', 5) if isinstance(payload, dict) else None
    if type(seat) is not int or not 1 <= seat <= TEACHER_TEST_SEAT or type(lesson) is not int or lesson not in LESSON_BANKS:
        abort(400)
    words, _ = LESSON_BANKS[lesson]
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        reset_id, cutoff = practice_reset(connection)
        if seat == TEACHER_TEST_SEAT:
            cutoff = 0
        previous = connection.execute(
            'SELECT questions FROM runs WHERE seat=? AND lesson=? AND rowid>? ORDER BY rowid DESC LIMIT 1',
            (seat, lesson, cutoff),
        ).fetchone()
        previous_questions = json.loads(previous['questions']) if previous else {}
        questions = {}
        for stage in STAGES:
            used = {question['i'] for question in previous_questions.get(stage, [])}
            pool = [index for index in range(len(words)) if index not in used]
            questions[stage] = []
            for index in random.sample(pool, QUESTIONS_PER_STAGE):
                question = {'i': index}
                if stage in ('listen', 'read'):
                    meaning = words[index][1]
                    distractors = sorted({word[1] for word in words if word[1] != meaning})
                    options = random.sample(distractors, 3) + [meaning]
                    random.shuffle(options)
                    question['options'] = options
                questions[stage].append(question)
        run_id = secrets.token_urlsafe(24)
        connection.execute(
            'INSERT INTO runs(id,seat,questions,lesson) VALUES(?,?,?,?)',
            (run_id, seat, json.dumps(questions, ensure_ascii=False), lesson),
        )
        heard = vocabulary_progress(connection, seat, lesson, reset_id)
    return jsonify(seat=seat, run_id=run_id, questions=questions, lesson=lesson, heard=heard)


@app.post('/resume')
def resume_practice():
    payload = request.get_json()
    run_id = payload.get('run_id') if isinstance(payload, dict) else None
    if not rewards.token(run_id):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN')
        run = connection.execute('SELECT rowid, * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not run:
            abort(404)
        reset_id, cutoff = practice_reset(connection)
        if run['seat'] != TEACHER_TEST_SEAT and run['rowid'] <= cutoff:
            abort(410)
        if run['lesson'] != payload.get('lesson', 5):
            abort(404)
        return jsonify(seat=run['seat'], run_id=run_id, lesson=run['lesson'], questions=json.loads(run['questions']),
                       answers=json.loads(run['answers']),
                       heard=vocabulary_progress(connection, run['seat'], run['lesson'], reset_id))


@app.post('/vocabulary/listened')
def save_vocabulary_listen():
    payload = request.get_json()
    if not isinstance(payload, dict):
        abort(400)
    run_id, index = payload.get('run_id'), payload.get('index')
    if not rewards.token(run_id) or type(index) is not int:
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        run = connection.execute('SELECT rowid, seat, lesson FROM runs WHERE id=?', (run_id,)).fetchone()
        if not run:
            abort(404)
        reset_id, cutoff = practice_reset(connection)
        if run['seat'] != TEACHER_TEST_SEAT and run['rowid'] <= cutoff:
            abort(410)
        terms = VOCABULARY_TERMS[run['lesson']]
        if not 0 <= index < len(terms):
            abort(400)
        connection.execute(
            'INSERT OR IGNORE INTO vocabulary_listens (reset_id, seat, lesson, term) VALUES (?,?,?,?)',
            (0 if run['seat'] == TEACHER_TEST_SEAT else reset_id, run['seat'], run['lesson'], terms[index]),
        )
    return jsonify(saved=True)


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
            or type(elapsed) is not int or not 0 <= elapsed <= STAGE_TIME_LIMITS_MS[stage]
            or not isinstance(value, str)
            or not isinstance(run_id, str) or len(run_id) != 32):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        run = connection.execute('SELECT rowid, * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not run:
            abort(401)
        reset_id, cutoff = practice_reset(connection)
        if run['seat'] != TEACHER_TEST_SEAT and run['rowid'] <= cutoff:
            return jsonify(error='practice_reset'), 410
        answers = json.loads(run['answers'])
        key = f'{stage}-{number}'
        if key in answers:
            return jsonify(answers[key])
        if vocabulary_locked(connection, run['seat'], run['lesson'], reset_id):
            return jsonify(error='vocabulary_required', lesson=run['lesson']), 403

        index = json.loads(run['questions'])[stage][number]['i']
        word, meaning, _, _ = LESSON_BANKS[run['lesson']][0][index]
        expected = meaning if stage in ('listen', 'read') else word
        timeout = elapsed >= STAGE_TIME_LIMITS_MS[stage] or payload.get('timeout') is True
        unavailable = not timeout and stage == 'speak' and payload.get('unavailable') is True
        value = '' if timeout or unavailable else value.strip()[:150]
        accepted = {normalize(expected)}
        if expected == 'everyone':
            accepted.add('everybody')
        if run['lesson'] == 6 and expected == 'show ... around':
            accepted.update(normalize(v) for v in ('show someone around', 'show me around', 'show you around'))
        if run['lesson'] == 6 and expected == 'a lot of':
            accepted.add('lots of')
        if stage == 'speak':
            accepted |= {' '.join(spelling) for spelling in accepted if spelling in ('am', 'pm')}
        answered_at = int(time.time())
        result = {
            'correct': not timeout and not unavailable and normalize(value) in accepted,
            'value': value,
            'expected': expected,
            'elapsed_ms': elapsed,
            'timeout': timeout,
            'unavailable': unavailable,
            'answered_at': answered_at,
        }
        answers[key] = result
        connection.execute(
            'UPDATE runs SET answers=?, finished=CASE WHEN ?=? THEN CURRENT_TIMESTAMP ELSE finished END WHERE id=?',
            (json.dumps(answers, ensure_ascii=False), len(answers), TOTAL_QUESTIONS, run['id']),
        )
        if value:
            record_practice_activity(connection, 'skills', run_id, answered_at)
    return jsonify(result)


@app.get('/admin')
def admin():
    if not teacher_signed_in():
        return render_template('admin.html', chatgpt_url=TEACHER_CHATGPT_URL)
    return teacher_records()


@app.post('/treasure/record')
def treasure_record():
    data = request.get_json(silent=True)
    try:
        values = treasure_records.validate(data, TEACHER_TEST_SEAT, int(time.time() * 1000))
    except ValueError:
        abort(400)
    ticket_status = None
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        treasure_records.save_round(connection, values)
        if values[6] == 'win':
            seat, round_id = values[:2]
            if treasure_records.verified_win(data, values) and treasure_records.is_saved_win(connection, seat, round_id):
                ticket_status = rewards.award_treasure_ticket(connection, seat, round_id)
            else:
                ticket_status = 'not_verified'
    return jsonify(ok=True, ticket_status=ticket_status)


@app.get('/reward')
def reward_page():
    return render_template('reward.html', seconds=rewards.PLAY_SECONDS, hits=rewards.HIT_GOAL,
                           tickets=rewards.TICKET_GOAL, holes=rewards.HOLE_COUNT)


@app.post('/reward/play')
def reward_play():
    now = time.time()
    data = request.get_json()
    if not isinstance(data, dict) or data.get('action') not in ('start', 'hit', 'finish'):
        abort(400)
    action = data['action']
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        reset_id, cutoff = practice_reset(connection)
        if action == 'start':
            eligible = rewards.eligible_attempt(
                connection, data, reset_id, cutoff, TEACHER_TEST_SEAT, QUESTIONS_PER_STAGE,
            )
            if not eligible:
                return jsonify(error='這次成績尚未達標，或作答紀錄同步中。請稍等再試。'), 403
            game = rewards.get_or_create_game(connection, *eligible, reset_id)
            if game['finished'] or now >= game['starts'] + rewards.PLAY_SECONDS:
                # Reconcile even if an older round was already marked finished.
                game = rewards.finish_game(connection, game)
                return jsonify(rewards.game_result(connection, game))
            return jsonify(
                done=False, game_id=game['id'], stage=rewards.STAGE_LABELS[game['stage']],
                start_in_ms=round((game['starts'] - time.time()) * 1000),
                step_ms=rewards.STEP_MS, positions=json.loads(game['positions']),
                hit_turns=[i for i in range(rewards.ROUND_COUNT) if game['hits'] & (1 << i)],
                ticket_status=rewards.ticket_status(connection, game),
            )
        game_id = data.get('game_id')
        if not rewards.token(game_id):
            abort(400)
        game = connection.execute('SELECT * FROM reward_games WHERE id=?', (game_id,)).fetchone()
        if not game or (game['seat'] != TEACHER_TEST_SEAT and game['reset_id'] != reset_id and not game['finished']):
            return jsonify(error='這場遊戲已失效，請回到關卡結果。'), 410
        if action == 'hit':
            turn, hole = data.get('turn'), data.get('hole')
            if type(turn) is not int or type(hole) is not int:
                abort(400)
            accepted = rewards.record_hit(connection, game, turn, hole, now)
            current = connection.execute('SELECT * FROM reward_games WHERE id=?', (game_id,)).fetchone()
            score = current['hits'].bit_count()
            return jsonify(accepted=accepted, score=score,
                           ticket_status=rewards.ticket_status(connection, current) if score >= rewards.HIT_GOAL else 'below_goal')
        if not game['finished']:
            remaining = game['starts'] + rewards.PLAY_SECONDS - now
            if remaining > 0:
                return jsonify(wait_ms=round(remaining * 1000) + 50)
        game = rewards.finish_game(connection, game)
        return jsonify(rewards.game_result(connection, game))


@app.post('/admin/rewards/redeem')
def redeem_reward():
    if not teacher_signed_in():
        abort(401)
    verify_teacher_form()
    seat = request.form.get('seat', type=int)
    if seat not in range(1, STUDENT_SEAT_LIMIT + 1):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        success = rewards.redeem_tickets(connection, seat, request.form.get('first_game'))
    return redirect(url_for('admin', mode='rewards', seat=seat, redeemed=int(success)), code=303)


@app.get('/mixed')
@app.get('/lesson/6/mixed', defaults={'lesson': 6})
def mixed_exam_page(lesson=5):
    seat = request.args.get('seat', type=int)
    return render_template('mixed.html', seat=seat, seat_limit=TEACHER_TEST_SEAT, lesson_number=lesson,
                           question_count=EXAM_SIZE, minutes=EXAM_SECONDS // 60)


@app.get('/random')
@app.get('/lesson/6/random', defaults={'lesson': 6})
def random_exam_page(lesson=5):
    seat = request.args.get('seat', type=int)
    return render_template('mixed.html', seat=seat, seat_limit=TEACHER_TEST_SEAT, lesson_number=lesson,
                           question_count=RANDOM_SIZE, minutes=EXAM_SECONDS // 60, random_exam=True)


@app.post('/random/start')
@app.post('/mixed/start')
@app.post('/lesson/6/random/start', defaults={'lesson': 6}, endpoint='start_random_exam_l6')
@app.post('/lesson/6/mixed/start', defaults={'lesson': 6}, endpoint='start_mixed_exam_l6')
def start_mixed_exam(lesson=5):
    data = request.get_json()
    seat = data.get('seat') if isinstance(data, dict) else None
    if type(seat) is not int or not 1 <= seat <= TEACHER_TEST_SEAT:
        abort(400)
    size = RANDOM_SIZE if request.path.endswith('/random/start') else EXAM_SIZE
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        reset_id, _ = practice_reset(connection)
        if vocabulary_locked(connection, seat, lesson, reset_id):
            return jsonify(error='vocabulary_required', lesson=lesson), 403
        previous = connection.execute(
            'SELECT questions FROM mixed_exams WHERE reset_id=? AND seat=? AND lesson=? AND json_array_length(questions)=? ORDER BY rowid DESC LIMIT 1',
            (reset_id, seat, lesson, size),
        ).fetchone()
        questions = make_exam(json.loads(previous['questions']) if previous else [], size, lesson)
        exam_id = secrets.token_urlsafe(24)
        deadline = time.time() + EXAM_SECONDS
        connection.execute(
            'INSERT INTO mixed_exams(id, seat, reset_id, deadline, questions, lesson) VALUES (?, ?, ?, ?, ?, ?)',
            (exam_id, seat, reset_id, deadline, json.dumps(questions, ensure_ascii=False), lesson),
        )
    return jsonify(id=exam_id, **mixed_snapshot(seat, deadline, questions, []))


def mixed_snapshot(seat, deadline, questions, answers):
    size = len(questions)
    remaining = max(0, round((deadline - time.time()) * 1000)) if deadline else None
    if len(answers) == size or remaining == 0:
        return dict(seat=seat, done=True, expired=len(answers) < size, metrics=score_metrics(answers, size),
                    details=exam_details(questions, answers))
    return dict(seat=seat, done=False, remaining_ms=remaining, index=len(answers),
                question=public_question(questions[len(answers)]))


@app.post('/random/state')
@app.post('/mixed/state')
@app.post('/lesson/6/random/state', defaults={'lesson': 6}, endpoint='random_exam_state_l6')
@app.post('/lesson/6/mixed/state', defaults={'lesson': 6}, endpoint='mixed_exam_state_l6')
def mixed_exam_state(lesson=5):
    data = request.get_json()
    exam_id = data.get('id') if isinstance(data, dict) else None
    if not isinstance(exam_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32}', exam_id):
        abort(400)
    submitting = 'index' in data
    random_mode = request.path.endswith('/random/state')
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE' if submitting or random_mode else 'BEGIN')
        exam = connection.execute('SELECT * FROM mixed_exams WHERE id=? AND lesson=?', (exam_id, lesson)).fetchone()
        if not exam:
            abort(404)
        reset_id, _ = practice_reset(connection)
        if exam['seat'] != TEACHER_TEST_SEAT and exam['reset_id'] != reset_id:
            abort(410)
        questions, answers = json.loads(exam['questions']), json.loads(exam['answers'])
        size = RANDOM_SIZE if random_mode else EXAM_SIZE
        if len(questions) != size:
            abort(404)
        deadline = exam['deadline']
        # Legacy untimed attempts get a deadline on first return. Completed
        # attempts keep their historical score and are never retroactively timed.
        if random_mode and not deadline and len(answers) < size:
            deadline = time.time() + EXAM_SECONDS
            connection.execute('UPDATE mixed_exams SET deadline=? WHERE id=?', (deadline, exam_id))
        if submitting:
            index, value = data['index'], data.get('value')
            if (type(index) is not int or not 0 <= index < size
                    or index > len(answers) or not isinstance(value, str) or len(value) > 250):
                abort(400)
            if index == len(answers) and (not deadline or time.time() < deadline):
                value = value.strip()
                answered_at = int(time.time())
                answers.append({'value': value, 'correct': answer_exam_question(questions[index], value, normalize, lesson),
                                'answered_at': answered_at})
                connection.execute(
                    'UPDATE mixed_exams SET answers=? WHERE id=?',
                    (json.dumps(answers, ensure_ascii=False), exam_id),
                )
                if value:
                    record_practice_activity(connection, 'mixed', exam_id, answered_at)
    return jsonify(mixed_snapshot(exam['seat'], deadline, questions, answers))


@app.post('/sentence/start')
def start_sentence_practice():
    payload = request.get_json()
    seat = payload.get('seat') if isinstance(payload, dict) else None
    lesson = payload.get('lesson', 5) if isinstance(payload, dict) else None
    if (type(seat) is not int or not 1 <= seat <= TEACHER_TEST_SEAT
            or type(lesson) is not int or lesson not in LESSON_BANKS):
        abort(400)
    session_id = secrets.token_urlsafe(24)
    now = int(time.time())
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        reset_id, _ = practice_reset(connection)
        if vocabulary_locked(connection, seat, lesson, reset_id):
            return jsonify(error='vocabulary_required', lesson=lesson), 403
        connection.execute(
            'INSERT INTO sentence_sessions(id, seat, reset_id, started, lesson) VALUES (?, ?, ?, ?, ?)',
            (session_id, seat, reset_id, now, lesson),
        )
    return jsonify(id=session_id, duration=DURATION_SECONDS)


@app.get('/lesson/6/sentences')
def lesson_six_sentences():
    return app.send_static_file('sentences.html')


@app.post('/sentence/result')
def save_sentence_result():
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    session_id, round_id, stage = data.get('session_id'), data.get('round_id'), data.get('stage')
    if (not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32}', session_id)
            or not isinstance(round_id, str) or not re.fullmatch(r'[a-f0-9-]{36}', round_id)
            or type(stage) is not int or not 0 <= stage < len(STAGE_NAMES)):
        abort(400)
    question_ids = data.get('ids')
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        attempt = connection.execute('SELECT * FROM sentence_sessions WHERE id=?', (session_id,)).fetchone()
        if not attempt:
            abort(404)
        try:
            answers = grade_sentence_round(stage, question_ids, data.get('answers'), attempt['lesson'])
        except ValueError:
            abort(400)
        ids_json = json.dumps(question_ids)
        reset_id, _ = practice_reset(connection)
        if attempt['seat'] != TEACHER_TEST_SEAT and attempt['reset_id'] != reset_id:
            abort(410)
        # Keep a retry window for answers queued while the student was offline.
        now = int(time.time())
        if now - attempt['started'] > 24 * 60 * 60:
            abort(410)
        previous = connection.execute(
            'SELECT stage, question_ids, answers FROM sentence_results WHERE session_id=? AND round_id=?',
            (session_id, round_id),
        ).fetchone()
        before = []
        saved_count = 0
        if previous:
            before = json.loads(previous['answers'])
            saved_count = sum(bool(item['value']) for item in before)
            shared = min(saved_count, len(data['answers']))
            if (previous['stage'] != stage or previous['question_ids'] != ids_json
                    or [item['value'] for item in before[:shared]] != data['answers'][:shared]):
                abort(409)
            if len(data['answers']) <= saved_count:
                return jsonify(saved=True)
        answer_times = data.get('answer_times_ms')
        count = len(data['answers'])
        if not isinstance(answer_times, list) or len(answer_times) != count:
            answer_times = [None] * (count - 1) + [data.get('answered_ms')]
        for index in range(count):
            if index < saved_count:
                if 'answered_at' in before[index]:
                    answers[index]['answered_at'] = before[index]['answered_at']
                continue
            elapsed = answer_times[index]
            if type(elapsed) is int and 0 <= elapsed <= DURATION_SECONDS * 1000:
                answers[index]['answered_at'] = min(now, attempt['started'] + elapsed // 1000)
            elif index == count - 1:
                answers[index]['answered_at'] = now
        connection.execute(
            'INSERT INTO sentence_results(session_id, round_id, stage, question_ids, answers) '
            'VALUES (?, ?, ?, ?, ?) ON CONFLICT(session_id, round_id) DO UPDATE SET '
            'answers=excluded.answers, updated=CURRENT_TIMESTAMP',
            (session_id, round_id, stage, ids_json, json.dumps(answers, ensure_ascii=False)),
        )
        record_practice_activity(connection, 'sentences', session_id, answers[count - 1]['answered_at'])
    return jsonify(saved=True)


def teacher_signed_in():
    return session.get('teacher_expires', 0) > time.time()


@app.post('/auth/chatgpt/complete')
def complete_teacher_login():
    site = urlsplit(TEACHER_CHATGPT_URL)
    origin = f'{site.scheme}://{site.netloc}'
    if not TEACHER_PROXY_TOKEN or not site.netloc or request.headers.get('Origin') != origin:
        abort(403)
    ticket = request.form.get('ticket', '')
    match = re.fullmatch(r'([0-9]{10})\.([0-9a-f]{32})\.([0-9a-f]{64})', ticket)
    if not match:
        abort(403)
    issued, nonce, signature = match.groups()
    now = int(time.time())
    expiry = int(issued) + 90
    if int(issued) > now + 10 or expiry < now:
        return render_template('admin.html', chatgpt_url=TEACHER_CHATGPT_URL,
                               login_notice='登入連結已過期，請重新登入。'), 401
    signed = f'teacher-login.v1.{issued}.{nonce}'.encode()
    expected = hmac.digest(TEACHER_PROXY_TOKEN.encode(), signed, 'sha256').hex()
    if not hmac.compare_digest(signature, expected):
        abort(403)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('DELETE FROM teacher_login_tickets WHERE expires<?', (now,))
        used = connection.execute(
            'INSERT OR IGNORE INTO teacher_login_tickets(nonce, expires) VALUES (?,?)',
            (nonce, expiry),
        ).rowcount
        if used != 1:
            return render_template('admin.html', chatgpt_url=TEACHER_CHATGPT_URL,
                                   login_notice='這個登入連結已使用，請重新登入。'), 401
    session.clear()
    session['teacher_expires'] = now + 8 * 60 * 60
    session['teacher_csrf'] = secrets.token_urlsafe(32)
    return redirect(url_for('admin'), code=303)


def verify_teacher_form():
    expected = session.get('teacher_csrf', '')
    submitted = request.form.get('csrf_token', '')
    if not expected or not hmac.compare_digest(expected.encode(), submitted.encode()):
        abort(403)


@app.post('/logout')
def teacher_logout():
    verify_teacher_form()
    session.clear()
    return redirect(url_for('admin'), code=303)


def taipei_time(value):
    if not value:
        return ''
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).astimezone(
        TAIPEI
    ).strftime('%m/%d %H:%M')


def practice_times(started, last_answer, has_answers, now):
    def timestamp(value):
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp() if isinstance(value, str) else value

    def display(value):
        return datetime.fromtimestamp(value, TAIPEI).strftime('%Y/%m/%d %H:%M:%S')

    last = timestamp(last_answer)
    idle_end = last + PRACTICE_IDLE_SECONDS if last is not None else None
    return {
        'started': display(timestamp(started)) if started else '未留存時間',
        'last_answer': display(last) if last is not None else None,
        'end': display(idle_end) if idle_end is not None and now >= idle_end else None,
        'pending_end': display(idle_end) if idle_end is not None and now < idle_end else None,
        'end_status': '等待滿 3 分鐘' if last is not None else '未留存末次作答時間' if has_answers else '尚未作答',
    }


def skill_practice_times(record, answers, now):
    final_answer = next(reversed(answers.values()), {})
    recorded_end = record['finished'] if final_answer.get('value') or final_answer.get('correct') else None
    has_answers = any(item.get('value') or item.get('correct') for item in answers.values())
    return practice_times(record['started'], record['last_answer'] or recorded_end, has_answers, now)


def score_metrics(items, possible):
    answered = sum(bool(item.get('value')) or bool(item.get('correct')) for item in items)
    correct = sum(bool(item.get('correct')) for item in items)
    return {
        'correct': correct, 'answered': answered, 'possible': possible,
        'score': round(100 * correct / possible, 1),
        'accuracy': round(100 * correct / answered, 1) if answered else None,
    }


def teacher_records():
    seat = request.args.get('seat', type=int)
    page = min(1_000_000, max(1, request.args.get('page', default=1, type=int)))
    mode = request.args.get('mode')
    if mode == 'treasure':
        seat = seat if seat in range(1, TEACHER_TEST_SEAT + 1) else None
        with database() as connection:
            connection.execute('BEGIN')
            summary, totals, latest, rows, has_next = treasure_records.report(connection, seat, page, STUDENT_SEAT_LIMIT)
        return render_template('admin.html', mode='treasure', rows=rows, treasure_summary=summary,
                               totals=totals, latest=latest, seat=seat, page=page, has_next=has_next,
                               student_limit=STUDENT_SEAT_LIMIT, test_seat=TEACHER_TEST_SEAT,
                               student_url=STUDENT_SITE_URL, csrf_token=session['teacher_csrf'])
    if mode == 'rewards':
        return teacher_reward_records(seat if seat in range(1, TEACHER_TEST_SEAT + 1) else None)
    if seat not in range(1, STUDENT_SEAT_LIMIT + 1):
        seat = None
    if mode == 'sentences':
        return teacher_sentence_records(seat, page)
    if mode in ('mixed', 'random', 'mixed6', 'random6'):
        return teacher_mixed_records(seat, page, mode)
    lesson = 6 if mode == 'lesson6' else 5
    clause, parameters = ('AND seat=?', (seat,)) if seat is not None else ('', ())
    with database() as connection:
        connection.execute('BEGIN')
        _, cutoff = practice_reset(connection)
        totals = {row['seat']: row['count'] for row in connection.execute(
            'SELECT seat, count(*) AS count FROM runs WHERE lesson=? AND rowid>? AND seat BETWEEN 1 AND ? GROUP BY seat',
            (lesson, cutoff, STUDENT_SEAT_LIMIT),
        )}
        records = connection.execute(
            'SELECT runs.*, a.last_answer FROM runs LEFT JOIN practice_activity a '
            "ON a.kind='skills' AND a.attempt_id=runs.id "
            f'WHERE runs.lesson=? AND runs.rowid>? AND seat BETWEEN 1 AND ? {clause} ORDER BY runs.rowid DESC LIMIT 26 OFFSET ?',
            (lesson, cutoff, STUDENT_SEAT_LIMIT, *parameters, (page - 1) * 25),
        ).fetchall()
        latest = connection.execute(
            'SELECT seat, started, finished, answers, a.last_answer FROM runs '
            "LEFT JOIN practice_activity a ON a.kind='skills' AND a.attempt_id=runs.id "
            'WHERE runs.rowid IN ('
            f'SELECT MAX(rowid) FROM runs WHERE lesson=? AND rowid>? AND seat BETWEEN 1 AND ? {clause} GROUP BY seat)',
            (lesson, cutoff, STUDENT_SEAT_LIMIT, *parameters),
        ).fetchall()
    now = time.time()
    overview = {}
    for record in latest:
        answers = json.loads(record['answers'])
        overview[record['seat']] = {
            'answered': len(answers),
            'correct': sum(bool(answer['correct']) for answer in answers.values()),
            'completed': bool(record['finished']),
            **skill_practice_times(record, answers, now),
        }
    rows = []
    for record in records[:25]:
        answers = json.loads(record['answers'])
        groups = {stage: [answers[f'{stage}-{n}'] for n in range(QUESTIONS_PER_STAGE)
                          if f'{stage}-{n}' in answers] for stage in STAGES}
        rows.append({
            'seat': record['seat'], 'finished': bool(record['finished']),
            **skill_practice_times(record, answers, now),
            'answered': len(answers), 'groups': groups,
            'metrics': {stage: score_metrics(items, QUESTIONS_PER_STAGE) for stage, items in groups.items()},
            'timeouts': sum(bool(item.get('timeout')) for item in answers.values()),
        })
    latest_answers = [json.loads(record['answers']) for record in latest]
    chart = {
        title: score_metrics(
            [item for answers in latest_answers for key, item in answers.items() if key.startswith(stage + '-')],
            len(latest_answers) * QUESTIONS_PER_STAGE,
        )
        for stage, title in STAGES.items()
    } if latest_answers else {}
    return render_template('admin.html', rows=rows, stages=STAGES, totals=totals,
                           seat=seat, page=page, has_next=len(records) > 25, mode='lesson6' if lesson == 6 else 'skills',
                           overview=overview, class_summary=class_overview() if seat is None else None,
                           chart=chart, student_url=STUDENT_SITE_URL,
                           csrf_token=session['teacher_csrf'])


@app.get('/admin/overview')
def admin_overview():
    if not teacher_signed_in():
        abort(401)
    return render_template('admin_overview.html', class_summary=class_overview())


@app.get('/admin/weekly')
def admin_weekly():
    if not teacher_signed_in():
        return redirect(url_for('admin'))
    seat = request.args.get('seat', 1, type=int)
    if not 1 <= seat <= TEACHER_TEST_SEAT:
        abort(400)
    with database() as connection:
        connection.execute('BEGIN')
        code = weekly_access_code(connection, seat)
        return render_weekly_report(connection, seat, teacher=True, code=code)


def weekly_access_code(connection, seat):
    row = connection.execute('SELECT code FROM weekly_access_codes WHERE seat=?', (seat,)).fetchone()
    return row['code'] if row else ''


def weekly_code_fingerprint(code):
    return hashlib.sha256(code.encode()).hexdigest()


@app.post('/admin/weekly/code')
def update_weekly_code():
    if not teacher_signed_in():
        abort(401)
    verify_teacher_form()
    seat = request.form.get('seat', type=int)
    if seat not in range(1, TEACHER_TEST_SEAT + 1):
        abort(400)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        current = weekly_access_code(connection, seat)
        expected = request.form.get('previous_code', '')
        if hmac.compare_digest(weekly_code_fingerprint(current).encode(), expected.encode()):
            while True:
                code = str(100000 + secrets.randbelow(900000))
                if not connection.execute('SELECT 1 FROM weekly_access_codes WHERE code=?', (code,)).fetchone():
                    break
            connection.execute(
                'INSERT INTO weekly_access_codes(seat, code) VALUES (?,?) '
                'ON CONFLICT(seat) DO UPDATE SET code=excluded.code',
                (seat, code),
            )
            connection.execute('DELETE FROM weekly_code_attempts WHERE seat=?', (seat,))
    return redirect(url_for('admin_weekly', seat=seat, week=request.form.get('week')), code=303)


@app.post('/weekly/access')
def family_entry():
    seat = request.form.get('seat', type=int)
    if seat is None or not 1 <= seat <= STUDENT_SEAT_LIMIT:
        return parent_entry_error('seat')
    return family_weekly(seat, from_home=True)


def parent_entry_error(error, seat=None):
    return redirect(url_for('home', parent_error=error, parent_seat=seat,
                            _anchor='parent-access'), code=303)


@app.route('/weekly/<int:seat>', methods=['GET', 'POST'])
def family_weekly(seat, from_home=False):
    if not 1 <= seat <= TEACHER_TEST_SEAT:
        abort(404)
    if not from_home and request.method == 'POST' and request.form.get('action') == 'logout':
        grant = session.get('weekly_grant', {})
        if grant.get('seat') == seat:
            session.pop('weekly_grant', None)
        return redirect(url_for('family_weekly', seat=seat), code=303)
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE' if request.method == 'POST' else 'BEGIN')
        code = weekly_access_code(connection, seat)
        fingerprint = weekly_code_fingerprint(code)
        if request.method == 'POST':
            now = int(time.time())
            attempts = connection.execute(
                'SELECT window_started, failures FROM weekly_code_attempts WHERE seat=?', (seat,),
            ).fetchone()
            active_window = attempts is not None and now - attempts['window_started'] < 600
            if active_window and attempts['failures'] >= 10:
                if from_home:
                    return parent_entry_error('rate_limited', seat)
                return render_template('weekly_access.html', seat=seat, rate_limited=True), 429
            entered = request.form.get('code', '').replace('-', '').strip().upper()
            if code and hmac.compare_digest(fingerprint, weekly_code_fingerprint(entered)):
                connection.execute('DELETE FROM weekly_code_attempts WHERE seat=?', (seat,))
                session['weekly_grant'] = {'seat': seat, 'code': fingerprint, 'expires': time.time() + 8 * 3600}
                return redirect(url_for('family_weekly', seat=seat, week=request.args.get('week')), code=303)
            if code:
                connection.execute(
                    'INSERT INTO weekly_code_attempts VALUES (?,?,?) ON CONFLICT(seat) DO UPDATE SET '
                    'window_started=excluded.window_started, failures=excluded.failures',
                    (seat, attempts['window_started'] if active_window else now,
                     attempts['failures'] + 1 if active_window else 1),
                )
            if from_home:
                return parent_entry_error('code', seat)
            return render_template('weekly_access.html', seat=seat, invalid=True), 403
        grant = session.get('weekly_grant', {})
        if (not code or grant.get('seat') != seat or grant.get('expires', 0) <= time.time()
                or not hmac.compare_digest(fingerprint, grant.get('code', ''))):
            return render_template('weekly_access.html', seat=seat)
        return render_weekly_report(connection, seat, teacher=False, code='')


def render_weekly_report(connection, seat, *, teacher, code):
    today = datetime.now(TAIPEI).date()
    friday = selected_week(request.args.get('week'), today)
    report = week_report(connection, seat, friday, TAIPEI)
    return render_template('admin_weekly.html', seat=seat, seats=range(1, TEACHER_TEST_SEAT + 1),
                           test_seat=TEACHER_TEST_SEAT, teacher=teacher,
                           endpoint='admin_weekly' if teacher else 'family_weekly',
                           access_code=code if code.isdigit() else '-'.join(code[i:i + 4] for i in range(0, len(code), 4)),
                           previous_code=weekly_code_fingerprint(code), csrf_token=session.get('teacher_csrf'),
                           friday=friday, thursday=friday + timedelta(days=6),
                           previous=friday - timedelta(days=7), following=friday + timedelta(days=7),
                           report=report, today=today, minimum=MIN_ANSWERS,
                           strong_rate=STRONG_RATE, review_rate=REVIEW_RATE)


def class_overview():
    now = time.time()
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        rewards.recover_unissued_tickets(connection, now)
        reset_id, cutoff = practice_reset(connection)
        records = connection.execute('''
            SELECT CASE WHEN s.lesson=6 THEN 'lesson6' ELSE 'skills' END AS mode, s.seat, s.started, s.finished, s.answers,
                   a.last_answer, NULL AS legacy_last, CAST(strftime('%s', s.started) AS INTEGER) AS start_order
            FROM runs s LEFT JOIN practice_activity a ON a.kind='skills' AND a.attempt_id=s.id
            WHERE s.rowid IN (SELECT MAX(rowid) FROM runs WHERE rowid>? AND seat BETWEEN 1 AND ? GROUP BY seat)
            UNION ALL
            SELECT CASE WHEN s.lesson=6 THEN 'sentences6' ELSE 'sentences' END, s.seat, s.started, NULL, NULL, a.last_answer,
                   (SELECT MAX(updated) FROM sentence_results WHERE session_id=s.id), s.started
            FROM sentence_sessions s LEFT JOIN practice_activity a ON a.kind='sentences' AND a.attempt_id=s.id
            WHERE s.rowid IN (SELECT MAX(rowid) FROM sentence_sessions WHERE reset_id=? AND seat BETWEEN 1 AND ? GROUP BY seat)
            UNION ALL
            SELECT (CASE WHEN json_array_length(s.questions)=20 THEN 'random' ELSE 'mixed' END)
                   || (CASE WHEN s.lesson=6 THEN '6' ELSE '' END), s.seat, s.started, NULL, s.answers, a.last_answer, NULL,
                   CAST(strftime('%s', s.started) AS INTEGER)
            FROM mixed_exams s LEFT JOIN practice_activity a ON a.kind='mixed' AND a.attempt_id=s.id
            WHERE s.rowid IN (SELECT MAX(rowid) FROM mixed_exams WHERE reset_id=? AND seat BETWEEN 1 AND ? GROUP BY seat)
            ORDER BY start_order DESC, mode ASC
        ''', (cutoff, TEACHER_TEST_SEAT, reset_id, TEACHER_TEST_SEAT, reset_id, TEACHER_TEST_SEAT)).fetchall()
        tickets = {row['seat']: row for row in connection.execute('''
            SELECT seat, COUNT(*) AS available, MAX(stage IN (?,?)) AS has_mixed
            FROM available_reward_tickets WHERE seat BETWEEN 1 AND ? GROUP BY seat
        ''', (*rewards.MIXED_STAGES, TEACHER_TEST_SEAT))}
        number_passes = number_practice.pass_counts(connection)
    latest = {}
    for record in records:
        mode, seat = record['mode'], record['seat']
        if seat in latest:
            continue
        if mode in ('skills', 'lesson6'):
            timing = skill_practice_times(record, json.loads(record['answers']), now)
        else:
            last_answer = record['last_answer'] or record['legacy_last']
            has_answers = any(item.get('value') or item.get('correct') for item in json.loads(record['answers'] or '[]'))
            timing = practice_times(record['started'], last_answer, has_answers, now)
        latest[seat] = dict(mode=mode, **timing)
    return {
        'latest': latest, 'tickets': tickets, 'ticket_goal': rewards.TICKET_GOAL,
        'number_passes': number_passes, 'number_goal': number_practice.PASS_GOAL,
        'seats': range(1, TEACHER_TEST_SEAT + 1), 'test_seat': TEACHER_TEST_SEAT,
        'updated': datetime.fromtimestamp(now, TAIPEI).strftime('%H:%M:%S'),
    }


def teacher_reward_records(seat):
    selected = (seat,) if seat else range(1, STUDENT_SEAT_LIMIT + 1)
    rows = {number: [] for number in selected}
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        rewards.recover_unissued_tickets(connection, time.time())
        number_passes = number_practice.pass_counts(connection)
        redeemed_gifts = {row['seat']: dict(count=row['count'], latest=taipei_time(row['latest']))
                          for row in connection.execute(
                              'SELECT seat, COUNT(*) AS count, MAX(redeemed) AS latest '
                              'FROM reward_gifts WHERE (? IS NULL OR seat=?) GROUP BY seat', (seat, seat)
                          )}
        tickets = connection.execute(
            'SELECT t.*, r.hits FROM available_reward_tickets t '
            'LEFT JOIN reward_games r ON r.id=t.game_id '
            'WHERE t.seat BETWEEN 1 AND ? AND (? IS NULL OR t.seat=?) ORDER BY t.earned, t.game_id',
            (TEACHER_TEST_SEAT if seat == TEACHER_TEST_SEAT else STUDENT_SEAT_LIMIT, seat, seat),
        ).fetchall()
        recent_games = {number: [] for number in selected}
        games = connection.execute(
            'SELECT * FROM (SELECT r.*, ROW_NUMBER() OVER '
            '(PARTITION BY seat ORDER BY starts DESC, id DESC) AS position '
            'FROM reward_games r WHERE seat BETWEEN 1 AND ? AND (? IS NULL OR seat=?) '
            'AND (finished=1 OR starts+?<=?)) WHERE position<=5 ORDER BY starts DESC, id DESC',
            (TEACHER_TEST_SEAT if seat == TEACHER_TEST_SEAT else STUDENT_SEAT_LIMIT,
             seat, seat, rewards.PLAY_SECONDS, time.time()),
        ).fetchall()
        for game in games:
            result = rewards.ticket_status(connection, game)
            recent_games[game['seat']].append(dict(
                stage=rewards.STAGE_LABELS.get(game['stage'], game['stage']),
                score=game['hits'].bit_count(), at=datetime.fromtimestamp(game['starts'], TAIPEI).strftime('%m/%d %H:%M'),
                status=rewards.TICKET_STATUS_LABELS[result],
            ))
    for ticket in tickets:
        rows[ticket['seat']].append(dict(
            stage=rewards.STAGE_LABELS.get(ticket['stage'], ticket['stage']),
            score=ticket['hits'].bit_count() if ticket['hits'] is not None else None,
            at=taipei_time(ticket['earned']), is_mixed=ticket['stage'] in rewards.MIXED_STAGES,
            game_id=ticket['game_id'],
        ))
    return render_template('admin.html', mode='rewards', rows=rows, seat=seat, recent_games=recent_games,
                           number_passes=number_passes, number_goal=number_practice.PASS_GOAL,
                           redeemed_gifts=redeemed_gifts,
                           hit_goal=rewards.HIT_GOAL, ticket_goal=rewards.TICKET_GOAL, redeemed=request.args.get('redeemed'),
                           test_seat=TEACHER_TEST_SEAT,
                           student_url=STUDENT_SITE_URL, csrf_token=session['teacher_csrf'])


def teacher_sentence_records(seat, page):
    seat_filter = 'AND s.seat=?' if seat is not None else ''
    seat_params = (seat,) if seat is not None else ()
    with database() as connection:
        connection.execute('BEGIN')
        reset_id, _ = practice_reset(connection)
        active = (
            'FROM sentence_sessions s LEFT JOIN sentence_results r ON s.id=r.session_id '
            "LEFT JOIN practice_activity a ON a.kind='sentences' AND a.attempt_id=s.id "
            'WHERE s.reset_id=? AND s.seat BETWEEN 1 AND ?'
        )
        scope = (reset_id, STUDENT_SEAT_LIMIT)
        totals = {row['seat']: row['count'] for row in connection.execute(
            f'SELECT s.seat, COUNT(*) AS count {active} GROUP BY s.seat', scope
        )}
        records = connection.execute(
            'SELECT s.seat, s.started, s.lesson, r.stage, r.answers, a.last_answer, '
            '(SELECT MAX(updated) FROM sentence_results WHERE session_id=s.id) AS legacy_last '
            f'{active} {seat_filter} '
            'ORDER BY COALESCE(r.updated, datetime(s.started, \'unixepoch\')) DESC, s.rowid DESC, r.rowid DESC '
            'LIMIT 26 OFFSET ?',
            (*scope, *seat_params, (page - 1) * 25),
        ).fetchall()
        latest = connection.execute(
            f'SELECT lesson, stage, answers FROM (SELECT s.lesson, r.stage, r.answers, ROW_NUMBER() OVER ('
            f'PARTITION BY s.seat, s.lesson, r.stage ORDER BY r.updated DESC, r.rowid DESC) AS rank '
            f'{active} {seat_filter} AND r.round_id IS NOT NULL) WHERE rank=1',
            (*scope, *seat_params),
        ).fetchall()
    by_stage = {}
    for row in latest:
        label = f"L{row['lesson']} {STAGE_NAMES[row['stage']]}"
        by_stage.setdefault(label, []).append(json.loads(row['answers']))
    chart = {
        label: score_metrics(
            [item for attempt in attempts for item in attempt], len(attempts) * QUESTION_COUNT
        )
        for label, attempts in by_stage.items()
    }
    rows = []
    now = time.time()
    for record in records[:25]:
        items = json.loads(record['answers']) if record['answers'] else []
        rows.append({
            'seat': record['seat'], 'title': f"L{record['lesson']} " + (STAGE_NAMES[record['stage']] if items else '尚未作答'),
            **practice_times(record['started'], record['last_answer'] or record['legacy_last'], bool(items), now),
            'items': items, 'metrics': score_metrics(items, QUESTION_COUNT) if items else None,
        })
    return render_template('admin.html', mode='sentences', rows=rows, totals=totals,
                           seat=seat, page=page, has_next=len(records) > 25,
                           chart=chart, student_url=STUDENT_SITE_URL, csrf_token=session['teacher_csrf'])


def teacher_mixed_records(seat, page, mode='mixed'):
    random_mode = mode in ('random', 'random6')
    lesson = 6 if mode.endswith('6') else 5
    size = RANDOM_SIZE if random_mode else EXAM_SIZE
    label = f'L{lesson} ' + ('隨機測驗' if random_mode else '綜合測驗')
    seat_filter = 'AND seat=?' if seat is not None else ''
    with database() as connection:
        connection.execute('BEGIN')
        reset_id, _ = practice_reset(connection)
        scope = (reset_id, STUDENT_SEAT_LIMIT, lesson, size)
        filters = (*scope, *((seat,) if seat is not None else ()))
        active = 'FROM mixed_exams WHERE reset_id=? AND seat BETWEEN 1 AND ? AND lesson=? AND json_array_length(questions)=?'
        totals = {row['seat']: row['count'] for row in connection.execute(
            f'SELECT seat, COUNT(*) AS count {active} GROUP BY seat', scope
        )}
        records = connection.execute(
            f'SELECT *, (SELECT last_answer FROM practice_activity WHERE kind=\'mixed\' '
            f'AND attempt_id=mixed_exams.id) AS last_answer {active} {seat_filter} ORDER BY rowid DESC LIMIT 26 OFFSET ?',
            (*filters, (page - 1) * 25),
        ).fetchall()
        latest = connection.execute(
            f'SELECT answers FROM mixed_exams WHERE rowid IN (SELECT MAX(rowid) {active} {seat_filter} GROUP BY seat)',
            filters,
        ).fetchall()
    now = time.time()
    rows = []
    for record in records[:25]:
        questions, answers = json.loads(record['questions']), json.loads(record['answers'])
        has_answers = any(item.get('value') or item.get('correct') for item in answers)
        status = '已完成' if len(answers) == size else '已截止' if record['deadline'] and now >= record['deadline'] else label
        rows.append(dict(seat=record['seat'], title=status, items=exam_details(questions, answers),
                         metrics=score_metrics(answers, size),
                         **practice_times(record['started'], record['last_answer'], has_answers, now)))
    chart = {label: score_metrics(
        [item for row in latest for item in json.loads(row['answers'])], len(latest) * size,
    )} if latest else {}
    return render_template('admin.html', mode=mode, rows=rows, totals=totals,
                           seat=seat, page=page, has_next=len(records) > 25,
                           chart=chart, student_url=STUDENT_SITE_URL, csrf_token=session['teacher_csrf'])


@app.route('/admin/reset', methods=['GET', 'POST'])
def reset_teacher_records():
    if not teacher_signed_in():
        if request.method == 'POST':
            abort(401)
        return redirect(url_for('admin'))
    submitting = request.method == 'POST'
    if submitting:
        verify_teacher_form()
    screen = {'student_url': STUDENT_SITE_URL, 'csrf_token': session['teacher_csrf']}
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE' if submitting else 'BEGIN')
        reset_id, cutoff = practice_reset(connection)
        if submitting and request.form.get('confirm') == 'yes':
            if request.form.get('reset_id') != str(reset_id):
                return render_template('admin.html', **screen,
                                       reset_notice='這次重置已經處理。'), 409
            connection.execute(
                'INSERT INTO practice_resets(through_run) '
                'SELECT COALESCE(MAX(rowid), 0) FROM runs WHERE seat BETWEEN 1 AND ?',
                (STUDENT_SEAT_LIMIT,),
            )
            return render_template('admin.html', **screen,
                                   reset_notice='所有練習已重置。')
        count = connection.execute(
            'SELECT COUNT(*) FROM runs WHERE rowid>? AND seat BETWEEN 1 AND ?',
            (cutoff, STUDENT_SEAT_LIMIT),
        ).fetchone()[0]
        count += connection.execute(
            'SELECT COUNT(*) FROM sentence_sessions s LEFT JOIN sentence_results r ON s.id=r.session_id '
            'WHERE s.reset_id=? AND s.seat BETWEEN 1 AND ?', (reset_id, STUDENT_SEAT_LIMIT),
        ).fetchone()[0]
        count += connection.execute(
            'SELECT COUNT(*) FROM mixed_exams WHERE reset_id=? AND seat BETWEEN 1 AND ?',
            (reset_id, STUDENT_SEAT_LIMIT),
        ).fetchone()[0]
    return render_template('admin.html', **screen, reset_id=reset_id,
                           reset_count=count, reset_needs_confirmation=submitting)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))

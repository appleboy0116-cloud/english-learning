"""Treasure hunt round snapshots and teacher-only reports."""
import json
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROUND_MS = 240_000
LEGACY_ROUND_MS = 420_000
ROUND_SIZE = 5
TAIPEI = ZoneInfo('Asia/Taipei')
STATES = {'playing', 'win', 'timeout', 'quit'}
ANSWER_KEY = json.loads(Path(__file__).with_name('treasure_answers.json').read_text(encoding='utf-8'))


def verified_win(data, values):
    if values[6] != 'win':
        return False
    answers = data.get('answers')
    if not isinstance(answers, list) or len(answers) != ROUND_SIZE:
        return False
    targets, lessons = set(), set()
    for entry in answers:
        if not isinstance(entry, list) or len(entry) != 2:
            return False
        index, answer = entry
        if type(index) is not int or not 0 <= index < len(ANSWER_KEY):
            return False
        lesson, target, expected = ANSWER_KEY[index]
        if answer != expected or target in targets:
            return False
        targets.add(target)
        lessons.add(lesson)
    return lessons == {5, 6}


def is_saved_win(connection, seat, round_id):
    return connection.execute(
        "SELECT 1 FROM treasure_rounds WHERE seat=? AND round_id=? AND status='win'",
        (seat, round_id),
    ).fetchone() is not None


def create_tables(connection):
    connection.execute('''
        CREATE TABLE IF NOT EXISTS treasure_rounds (
            seat INTEGER NOT NULL,
            round_id TEXT NOT NULL,
            started_ms INTEGER NOT NULL,
            elapsed_ms INTEGER NOT NULL,
            found INTEGER NOT NULL,
            wrong INTEGER,
            status TEXT NOT NULL,
            received_ms INTEGER NOT NULL,
            duration_ms INTEGER NOT NULL DEFAULT 420000,
            PRIMARY KEY (seat, round_id)
        )
    ''')
    if 'duration_ms' not in {column[1] for column in connection.execute('PRAGMA table_info(treasure_rounds)')}:
        try:
            connection.execute('ALTER TABLE treasure_rounds ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 420000')
        except sqlite3.OperationalError as error:
            if 'duplicate column name' not in str(error):
                raise
    connection.execute('CREATE INDEX IF NOT EXISTS treasure_rounds_started ON treasure_rounds(started_ms DESC, seat)')


def validate(data, seat_limit, now_ms):
    if not isinstance(data, dict):
        raise ValueError('invalid round')
    seat, rid, start, elapsed, found, wrong, status = (
        data.get(key) for key in ('seat', 'round_id', 'started_ms', 'elapsed_ms', 'found', 'wrong', 'status')
    )
    duration = data.get('duration_ms', LEGACY_ROUND_MS)
    if (type(duration) is not int or duration not in (ROUND_MS, LEGACY_ROUND_MS)
            or type(seat) is not int or not 1 <= seat <= seat_limit
            or not isinstance(rid, str) or not re.fullmatch(r'[0-9]{13}-[a-z0-9]{1,32}', rid)
            or type(start) is not int or start != int(rid.split('-')[0]) or not 1_000_000_000_000 <= start <= now_ms + duration
            or type(elapsed) is not int or not 0 <= elapsed <= duration
            or type(found) is not int or not 0 <= found <= ROUND_SIZE
            or (wrong is not None and (type(wrong) is not int or not 0 <= wrong <= 100_000))
            or not isinstance(status, str) or status not in STATES
            or (status == 'win') != (found == ROUND_SIZE)
            or (status == 'timeout' and elapsed != duration)):
        raise ValueError('invalid round')
    return seat, rid, start, elapsed, found, wrong, status, now_ms, duration


def save_round(connection, values):
    # A retry or an older tab cannot reopen a finished round or reduce its progress.
    connection.execute('''
        INSERT INTO treasure_rounds
            (seat, round_id, started_ms, elapsed_ms, found, wrong, status, received_ms, duration_ms)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(seat, round_id) DO UPDATE SET
            elapsed_ms = MAX(treasure_rounds.elapsed_ms, excluded.elapsed_ms),
            found = MAX(treasure_rounds.found, excluded.found),
            wrong = CASE WHEN treasure_rounds.wrong IS NULL OR excluded.wrong IS NULL
                        THEN NULL ELSE MAX(treasure_rounds.wrong, excluded.wrong) END,
            status = excluded.status,
            received_ms = MAX(treasure_rounds.received_ms, excluded.received_ms)
        WHERE treasure_rounds.status = 'playing'
            AND treasure_rounds.started_ms = excluded.started_ms
            AND treasure_rounds.duration_ms = excluded.duration_ms
            AND (excluded.status != 'playing' OR excluded.elapsed_ms >= treasure_rounds.elapsed_ms)
            AND excluded.found >= treasure_rounds.found
    ''', values)


def timestamp(ms):
    return datetime.fromtimestamp(ms / 1000, TAIPEI).strftime('%Y/%m/%d %H:%M:%S')


def display(row, now_ms):
    result = dict(row)
    state = row['status']
    result['label'] = {'win': '已通關', 'timeout': '時間到', 'quit': '自行結束',
                       'playing': '進行中' if now_ms < row['started_ms'] + row['duration_ms'] else '未回傳結束結果'}[state]
    result['started'] = timestamp(row['started_ms'])
    result['last_update'] = timestamp(row['started_ms'] + row['elapsed_ms'])
    result['ended'] = result['last_update'] if state != 'playing' else None
    seconds = row['elapsed_ms'] // 1000
    result['duration'] = f'{seconds // 60} 分 {seconds % 60:02d} 秒'
    return result


def report(connection, seat, page, student_limit):
    now_ms = int(time.time() * 1000)
    condition, params = ('seat=?', (seat,)) if seat else ('seat BETWEEN 1 AND ?', (student_limit,))
    aggregate = connection.execute(f'''
        SELECT COUNT(*) AS played,
            COUNT(DISTINCT seat) AS students,
            COALESCE(SUM(status='win'),0) AS wins,
            COALESCE(SUM(status!='playing'),0) AS ended,
            COALESCE(SUM(status='playing'),0) AS unfinished
        FROM treasure_rounds WHERE {condition}
    ''', params).fetchone()
    summary = dict(aggregate)
    summary['rate'] = round(100 * summary['wins'] / summary['ended']) if summary['ended'] else None
    totals = {r['seat']: dict(r) for r in connection.execute('''
        SELECT seat, COUNT(*) AS played, SUM(status='win') AS wins
        FROM treasure_rounds GROUP BY seat
    ''')}
    latest = {r['seat']: display(r, now_ms) for r in connection.execute('''
        SELECT t.* FROM treasure_rounds t
        WHERE t.rowid IN (
            SELECT rowid FROM (
                SELECT rowid, ROW_NUMBER() OVER (PARTITION BY seat ORDER BY started_ms DESC, rowid DESC) AS n
                FROM treasure_rounds
            ) WHERE n=1
        )
    ''')}
    records = connection.execute(f'''
        SELECT * FROM treasure_rounds WHERE {condition}
        ORDER BY started_ms DESC, rowid DESC LIMIT 26 OFFSET ?
    ''', (*params, (page - 1) * 25)).fetchall()
    return summary, totals, latest, [display(row, now_ms) for row in records[:25]], len(records) > 25

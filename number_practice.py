import json
import random
import re
import sqlite3

ROUND_SIZE = 10
PASS_GOAL = 5
ROUND_SECONDS = 180
QUESTIONS_PER_DIRECTION = ROUND_SIZE // 2

ONES = ('', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine',
        'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen',
        'seventeen', 'eighteen', 'nineteen')
TENS = ('', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety')


def english_number(number):
    if number < 20:
        return ONES[number]
    tens, ones = divmod(number, 10)
    return TENS[tens] if not ones else f'{TENS[tens]}-{ONES[ones]}'


def chinese_number(number):
    digits = '零一二三四五六七八九'
    tens, ones = divmod(number, 10)
    if not tens:
        return digits[ones]
    return (digits[tens] if tens > 1 else '') + '十' + (digits[ones] if ones else '')


def round_questions(data):
    if isinstance(data, list):
        return [(number, False) for number in data]
    english = set(data['english_indexes'])
    return [(number, index in english) for index, number in enumerate(data['numbers'])]


def correct_answer(number, to_english, answer):
    if answer is None:
        return False
    if not to_english:
        return bool(re.fullmatch(r'[0-9]{1,2}', str(answer))) and int(answer) == number
    normalized = re.sub(r'[\s\u2010\u2011\u2013-]+', ' ', answer.strip().casefold())
    return normalized == english_number(number).replace('-', ' ')


def create_table(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS number_rounds (
            id TEXT PRIMARY KEY,
            seat INTEGER NOT NULL,
            questions TEXT NOT NULL,
            answers TEXT,
            score INTEGER,
            deadline REAL
        )
    ''')
    if 'deadline' not in {row['name'] for row in db.execute('PRAGMA table_info(number_rounds)')}:
        try:
            db.execute('ALTER TABLE number_rounds ADD COLUMN deadline REAL')
        except sqlite3.OperationalError as error:
            if 'duplicate column name' not in str(error):
                raise
    db.execute('CREATE INDEX IF NOT EXISTS number_rounds_seat_score ON number_rounds(seat, score)')


def draw_questions(previous=None, excluded=()):
    pool = [number for number in range(1, 100) if number not in excluded]
    questions = random.sample(pool, ROUND_SIZE)
    while previous and set(questions) == set(previous):
        questions = random.sample(pool, ROUND_SIZE)
    return {'numbers': questions,
            'english_indexes': sorted(random.sample(range(ROUND_SIZE), QUESTIONS_PER_DIRECTION)),
            'staged': True}


def upgrade_unfinished_round(db, row):
    if row is None or row['score'] is not None:
        return row
    questions = json.loads(row['questions'])
    if isinstance(questions, dict) and questions.get('staged'):
        return row
    # Replace questions already exposed by the previous combined page.
    old_numbers = {number for number, _ in round_questions(questions)}
    db.execute(
        'UPDATE number_rounds SET questions=? WHERE id=? AND score IS NULL AND questions=?',
        (json.dumps(draw_questions(excluded=old_numbers)), row['id'], row['questions']),
    )
    return db.execute('SELECT * FROM number_rounds WHERE id=?', (row['id'],)).fetchone()


def active_part(row):
    return 2 if row['score'] is None and row['answers'] is not None else 1


def score_round(questions, answers):
    return sum(correct_answer(number, to_english, answer)
               for (number, to_english), answer in zip(questions, answers))


def check_deadline(db, row, now):
    row = upgrade_unfinished_round(db, row)
    if row is None or row['score'] is not None:
        return row
    if row['deadline'] is None:
        db.execute('UPDATE number_rounds SET deadline=? WHERE id=? AND deadline IS NULL AND score IS NULL',
                   (now + ROUND_SECONDS, row['id']))
    elif now >= row['deadline']:
        questions = round_questions(json.loads(row['questions']))
        answers = json.loads(row['answers']) if row['answers'] is not None else [None] * len(questions)
        db.execute('UPDATE number_rounds SET answers=?, score=? WHERE id=? AND score IS NULL',
                   (json.dumps(answers), score_round(questions, answers), row['id']))
    else:
        return row
    return db.execute('SELECT * FROM number_rounds WHERE id=?', (row['id'],)).fetchone()


def pass_counts(db):
    return {row['seat']: row['passes'] for row in db.execute(
        'SELECT seat, COUNT(*) AS passes FROM number_rounds WHERE score=? GROUP BY seat',
        (ROUND_SIZE,),
    )}


def pass_count(db, seat):
    return db.execute('SELECT COUNT(*) FROM number_rounds WHERE seat=? AND score=?',
                      (seat, ROUND_SIZE)).fetchone()[0]


def latest_questions(db, seat):
    previous = db.execute(
        'SELECT questions FROM number_rounds WHERE seat=? ORDER BY rowid DESC LIMIT 1', (seat,)
    ).fetchone()
    return [number for number, _ in round_questions(json.loads(previous['questions']))] if previous else None

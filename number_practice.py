import json
import random

ROUND_SIZE = 10
PASS_GOAL = 5

ONES = ('', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine',
        'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen',
        'seventeen', 'eighteen', 'nineteen')
TENS = ('', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety')


def english_number(number):
    if number < 20:
        return ONES[number]
    tens, ones = divmod(number, 10)
    return TENS[tens] if not ones else f'{TENS[tens]}-{ONES[ones]}'


def create_table(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS number_rounds (
            id TEXT PRIMARY KEY,
            seat INTEGER NOT NULL,
            questions TEXT NOT NULL,
            answers TEXT,
            score INTEGER
        )
    ''')
    db.execute('CREATE INDEX IF NOT EXISTS number_rounds_seat_score ON number_rounds(seat, score)')


def draw_questions(previous=None):
    questions = random.sample(range(1, 100), ROUND_SIZE)
    while previous and set(questions) == set(previous):
        questions = random.sample(range(1, 100), ROUND_SIZE)
    return questions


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
    return json.loads(previous['questions']) if previous else None

import json
import random
import re
import secrets
import time

from mixed_exam import EXAM_SIZE, RANDOM_SIZE, SKILLS
from number_practice import PASS_GOAL, pass_count
from sentence_scores import QUESTION_COUNT, STAGE_NAMES

PLAY_SECONDS = 20
HIT_GOAL = 27
TICKET_GOAL = 5
UNLOCK_SCORE = 80
STEP_MS = 700
HOLE_COUNT = 9
MIXED_STAGE = 'mixed:all'
MIXED_STAGES = (MIXED_STAGE, 'mixed6:all')
TREASURE_STAGE = 'treasure:all'
ROUND_COUNT = (PLAY_SECONDS * 1000 + STEP_MS - 1) // STEP_MS
STAGE_LABELS = {
    **{f'skills:{stage}': label for stage, label in SKILLS.items()},
    **{f'skills6:{stage}': 'L6 ' + label for stage, label in SKILLS.items()},
    **{f'sentences:{index}': label for index, label in enumerate(STAGE_NAMES)},
    **{f'sentences6:{index}': 'L6 ' + label for index, label in enumerate(STAGE_NAMES)},
    MIXED_STAGE: '綜合測驗',
    'mixed6:all': 'L6 綜合測驗',
    TREASURE_STAGE: '教室英文尋寶',
    'random:all': '隨機測驗',
    'random6:all': 'L6 隨機測驗',
}


def create_reward_tables(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS reward_games (
            id TEXT PRIMARY KEY,
            attempt TEXT NOT NULL,
            stage TEXT NOT NULL,
            seat INTEGER NOT NULL,
            reset_id INTEGER NOT NULL,
            starts REAL NOT NULL,
            positions TEXT NOT NULL,
            hits INTEGER NOT NULL DEFAULT 0,
            finished INTEGER NOT NULL DEFAULT 0,
            earned INTEGER NOT NULL DEFAULT 0,
            UNIQUE(attempt, stage)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS reward_gifts (
            id INTEGER PRIMARY KEY,
            seat INTEGER NOT NULL,
            redeemed TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS reward_tickets (
            seat INTEGER NOT NULL,
            stage TEXT NOT NULL,
            game_id TEXT PRIMARY KEY,
            earned TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            gift_id INTEGER
        )
    ''')
    db.execute('CREATE INDEX IF NOT EXISTS reward_tickets_seat ON reward_tickets(seat)')
    db.execute('''
        CREATE VIEW IF NOT EXISTS available_reward_tickets AS
        SELECT t.*
        FROM reward_tickets t
        JOIN (
            SELECT MIN(rowid) AS first_ticket FROM reward_tickets
            GROUP BY seat, stage HAVING COUNT(gift_id)=0
        ) grouped ON grouped.first_ticket=t.rowid
    ''')


def token(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{32}', value)


def eligible_attempt(db, data, reset_id, cutoff, test_seat, skill_size):
    source, category, stage = data.get('id'), data.get('kind'), data.get('stage')
    if not token(source) or not isinstance(stage, str):
        return None
    key = f'{category}:{stage}'
    if key == TREASURE_STAGE or key not in STAGE_LABELS:
        return None
    if category in ('skills', 'skills6'):
        lesson = 6 if category == 'skills6' else 5
        row = db.execute('SELECT rowid, seat, answers FROM runs WHERE id=? AND lesson=?', (source, lesson)).fetchone()
        if not row or (row['seat'] != test_seat and row['rowid'] <= cutoff):
            return None
        answers = [answer for name, answer in json.loads(row['answers']).items() if name.startswith(stage + '-')]
        expected = skill_size
    elif category in ('sentences', 'sentences6'):
        round_id = data.get('round')
        if not isinstance(round_id, str) or not re.fullmatch(r'[a-f0-9-]{36}', round_id):
            return None
        row = db.execute(
            'SELECT s.seat, s.reset_id, r.answers FROM sentence_sessions s '
            'JOIN sentence_results r ON s.id=r.session_id WHERE s.id=? AND r.round_id=? AND r.stage=? AND s.lesson=?',
            (source, round_id, int(stage), 6 if category == 'sentences6' else 5),
        ).fetchone()
        if not row or (row['seat'] != test_seat and row['reset_id'] != reset_id):
            return None
        source += ':' + round_id
        answers = [item for item in json.loads(row['answers']) if item['value']]
        expected = QUESTION_COUNT
    else:
        lesson = 6 if category.endswith('6') else 5
        row = db.execute('SELECT seat, reset_id, questions, answers, deadline FROM mixed_exams WHERE id=? AND lesson=?',
                         (source, lesson)).fetchone()
        if not row or (row['seat'] != test_seat and row['reset_id'] != reset_id):
            return None
        answers = json.loads(row['answers'])
        expected = RANDOM_SIZE if category in ('random', 'random6') else EXAM_SIZE
        if len(json.loads(row['questions'])) != expected:
            return None
        if row['deadline'] and row['deadline'] <= time.time():
            answers += [{}] * (expected - len(answers))
    if len(answers) != expected or 100 * sum(bool(answer.get('correct')) for answer in answers) < UNLOCK_SCORE * expected:
        return None
    return source, key, row['seat']


def get_or_create_game(db, attempt, stage, seat, reset_id):
    existing = db.execute('SELECT * FROM reward_games WHERE attempt=? AND stage=?', (attempt, stage)).fetchone()
    if existing:
        return existing
    positions = [random.randrange(HOLE_COUNT)]
    for _ in range(ROUND_COUNT - 1):
        next_hole = random.randrange(HOLE_COUNT - 1)
        positions.append(next_hole + (next_hole >= positions[-1]))
    game_id = secrets.token_urlsafe(24)
    db.execute(
        'INSERT INTO reward_games(id, attempt, stage, seat, reset_id, starts, positions) VALUES (?,?,?,?,?,?,?)',
        (game_id, attempt, stage, seat, reset_id, time.time() + 1, json.dumps(positions)),
    )
    return db.execute('SELECT * FROM reward_games WHERE id=?', (game_id,)).fetchone()


def player_summary(db, game):
    tickets = db.execute(
        'SELECT stage FROM available_reward_tickets WHERE seat=? ORDER BY earned, game_id',
        (game['seat'],),
    ).fetchall()
    keys = [ticket['stage'] for ticket in tickets]
    return {
        'count': len(keys),
        'ticket_count': len(tickets),
        'stages': [STAGE_LABELS[key] for key in keys],
        'has_mixed': any(stage in MIXED_STAGES for stage in keys),
        'numbers_ready': pass_count(db, game['seat']) >= PASS_GOAL,
    }


def ticket_status(db, game):
    # Use the actual ticket ledger, not just the historical game.earned flag.
    available = db.execute(
        'SELECT game_id FROM available_reward_tickets WHERE seat=? AND stage=?',
        (game['seat'], game['stage']),
    ).fetchone()
    if available and available['game_id'] == game['id']:
        return 'issued'
    if game['hits'].bit_count() < HIT_GOAL and not game['earned']:
        return 'below_goal'
    if available:
        return 'already_issued'
    redeemed = db.execute(
        'SELECT 1 FROM reward_tickets WHERE seat=? AND stage=? AND gift_id IS NOT NULL',
        (game['seat'], game['stage']),
    ).fetchone()
    if redeemed:
        return 'redeemed'
    return 'pending' if game['hits'].bit_count() >= HIT_GOAL else 'below_goal'


TICKET_STATUS_LABELS = {
    'issued': '已發券・可用',
    'already_issued': '此區塊已有券，不重複發放',
    'redeemed': '此區塊的券已核銷',
    'below_goal': '未達發券門檻',
    'pending': '達標但尚未發券',
}


def game_result(db, game):
    status = ticket_status(db, game)
    return dict(done=True, score=game['hits'].bit_count(), earned=status == 'issued',
                ticket_status=status, stage=STAGE_LABELS[game['stage']], **player_summary(db, game))


def record_hit(db, game, turn, hole, arrival):
    if not 0 <= turn < ROUND_COUNT or not 0 <= hole < HOLE_COUNT or game['finished']:
        return False
    elapsed = (arrival - game['starts']) * 1000
    # Allow transport and clock estimation jitter. The target still counts only once.
    if not turn * STEP_MS - 120 <= elapsed <= min((turn + 1) * STEP_MS, PLAY_SECONDS * 1000) + 650:
        return False
    if json.loads(game['positions'])[turn] != hole:
        return False
    hits = game['hits'] | (1 << turn)
    db.execute('UPDATE reward_games SET hits=? WHERE id=?', (hits, game['id']))
    if hits.bit_count() >= HIT_GOAL:
        award_ticket(db, game)
    return True


def issue_ticket(db, seat, stage, game_id, earned=None):
    db.execute(
        'INSERT OR IGNORE INTO reward_tickets(seat, stage, game_id, earned) '
        'SELECT ?,?,?,COALESCE(?, CURRENT_TIMESTAMP) WHERE NOT EXISTS '
        '(SELECT 1 FROM reward_tickets WHERE seat=? AND stage=?)',
        (seat, stage, game_id, earned, seat, stage),
    )


def award_treasure_ticket(db, seat, round_id):
    game_id = f'treasure:{seat}:{round_id}'
    issue_ticket(db, seat, TREASURE_STAGE, game_id)
    ticket = db.execute(
        'SELECT game_id, gift_id FROM reward_tickets WHERE seat=? AND stage=?',
        (seat, TREASURE_STAGE),
    ).fetchone()
    if ticket['gift_id'] is not None:
        return 'redeemed'
    return 'issued' if ticket['game_id'] == game_id else 'already_issued'


def award_ticket(db, game, earned=None):
    issue_ticket(db, game['seat'], game['stage'], game['id'], earned)
    db.execute('UPDATE reward_games SET earned=1 WHERE id=? '
               'AND EXISTS (SELECT 1 FROM reward_tickets WHERE game_id=?)', (game['id'], game['id']))


def finish_game(db, game):
    if game['hits'].bit_count() >= HIT_GOAL:
        award_ticket(db, game)
    db.execute('UPDATE reward_games SET finished=1 WHERE id=?', (game['id'],))
    return db.execute('SELECT * FROM reward_games WHERE id=?', (game['id'],)).fetchone()


def recover_unissued_tickets(db, now):
    games = db.execute(
        "SELECT r.*, datetime(r.starts + ?, 'unixepoch') AS round_end FROM reward_games r "
        'WHERE r.starts<=? AND r.hits>=? '
        'AND NOT EXISTS (SELECT 1 FROM reward_tickets t WHERE t.seat=r.seat AND t.stage=r.stage) '
        'ORDER BY r.starts, r.id',
        (PLAY_SECONDS, now - PLAY_SECONDS - 1, (1 << HIT_GOAL) - 1),
    ).fetchall()
    for game in games:
        if game['hits'].bit_count() >= HIT_GOAL:
            award_ticket(db, game, game['round_end'])


def redeem_tickets(db, seat, first_game):
    if pass_count(db, seat) < PASS_GOAL:
        return False
    unused = db.execute(
        'SELECT game_id, stage FROM available_reward_tickets WHERE seat=? '
        'ORDER BY (stage IN (?,?)) DESC, earned, game_id LIMIT ?',
        (seat, *MIXED_STAGES, TICKET_GOAL),
    ).fetchall()
    if len(unused) != TICKET_GOAL or unused[0]['stage'] not in MIXED_STAGES or unused[0]['game_id'] != first_game:
        return False
    gift_id = db.execute('INSERT INTO reward_gifts(seat) VALUES(?)', (seat,)).lastrowid
    db.executemany(
        'UPDATE reward_tickets SET gift_id=? WHERE game_id=?',
        [(gift_id, row['game_id']) for row in unused],
    )
    return True

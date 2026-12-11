"""Build seat-level reports for Friday-to-Thursday practice weeks."""

import json
from datetime import date, datetime, time, timedelta, timezone

from fractions import Fraction

from mixed_exam import EXAM_SIZE, RANDOM_SIZE, SKILLS
from sentence_scores import QUESTION_COUNT, STAGE_NAMES

MIN_ANSWERS = 5
STRONG_RATE = 80
REVIEW_RATE = 70
MIXED_LABEL = '綜合測驗'
RANDOM_LABEL = '隨機測驗'
ADVICE = {
    '聽力': '先聽一遍抓關鍵字，再跟讀原音，最後關掉文字重聽確認。',
    '口說': '先聽示範，再把重音和容易漏掉的尾音分開練，最後錄下整句回聽。',
    '閱讀': '先圈出人、事、時間等線索，再回到句子找證據後選答案。',
    '書寫': '先看中文提示拼出單字，再對照正解訂正，隔天遮住答案重寫。',
    '引導式翻譯': '先找主詞與動詞，再依提示組成句子，最後檢查時態。',
    '句子填空選擇題': '把選項逐一放回句子讀一遍，核對詞性、語意與時態。',
    '句子填空手寫題': '先判斷缺的是哪一類詞，寫完再核對拼字與單複數。',
    '依題意作答': '先圈出題目的疑問詞，再用完整句子回應對應的訊息。',
    '句子重組': '先排主詞和動詞，再補上其他詞，最後檢查語序。',
    RANDOM_LABEL: '訂正隨機測驗錯題，優先複習答錯的單字及句型。',
    MIXED_LABEL: '先重做本週綜合測驗的錯題，查閱題型明細，再重練錯誤較多的區塊。',
}

ADVICE.update({'L6 ' + label: ADVICE[label] for label in SKILLS.values()})

def friday_of(day):
    return day - timedelta(days=(day.weekday() - 4) % 7)


def selected_week(raw, today):
    if raw:
        try:
            requested = date.fromisoformat(raw)
        except ValueError:
            pass
        else:
            if 1900 <= requested.year <= 9998:
                return friday_of(requested)
    return friday_of(today)


def new_metric():
    return dict(answered=0, correct=0, timeout=0, skipped=0)


def count_answer(metric, answer):
    if answer.get('timeout'):
        metric['timeout'] += 1
    elif answer.get('unavailable'):
        metric['skipped'] += 1
    elif answer.get('value') or answer.get('correct'):
        metric['answered'] += 1
        metric['correct'] += int(bool(answer.get('correct')))
    else:
        metric['skipped'] += 1


def summarize(label, metric):
    count, correct = metric['answered'], metric['correct']
    rate = 100 * correct / count if count else None
    if not count:
        level = '尚無有效作答'
    elif count < MIN_ANSWERS:
        level = '樣本較少'
    elif rate >= STRONG_RATE:
        level = '本週強項'
    elif rate < REVIEW_RATE:
        level = '優先加強'
    else:
        level = '持續練習'
    return dict(label=label, rate=rate, level=level, **metric)


def utc_timestamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


def week_report(db, seat, friday, zone):
    start = int(datetime.combine(friday, time.min, zone).timestamp())
    stop = int(datetime.combine(friday + timedelta(days=7), time.min, zone).timestamp())
    metrics = {label: new_metric() for label in (*SKILLS.values(), *('L6 ' + label for label in SKILLS.values()), *STAGE_NAMES, MIXED_LABEL, RANDOM_LABEL)}
    mixed = {label: new_metric() for label in (*SKILLS.values(), *STAGE_NAMES)}
    estimated = 0

    def include(answer, fallback):
        nonlocal estimated
        at = answer.get('answered_at')
        if at is not None:
            return start <= at < stop
        if start <= fallback < stop:
            estimated += 1
            return True
        return False

    runs = db.execute(
        "SELECT started, answers, lesson FROM runs WHERE seat=? AND started < datetime(?, 'unixepoch')", (seat, stop)
    )
    for row in runs:
        fallback = utc_timestamp(row['started'])
        for key, answer in json.loads(row['answers']).items():
            label = SKILLS.get(key.split('-', 1)[0])
            if label and include(answer, fallback):
                count_answer(metrics['L6 ' + label if row['lesson'] == 6 else label], answer)

    sentences = db.execute(
        'SELECT s.started, r.stage, r.answers FROM sentence_sessions s '
        'JOIN sentence_results r ON r.session_id=s.id WHERE s.seat=? AND s.started<?', (seat, stop),
    )
    for row in sentences:
        label = STAGE_NAMES[row['stage']]
        for answer in json.loads(row['answers']):
            if (answer.get('value') or answer.get('correct')) and include(answer, row['started']):
                count_answer(metrics[label], answer)

    exams = db.execute(
        "SELECT started, questions, answers FROM mixed_exams WHERE seat=? AND started < datetime(?, 'unixepoch')",
        (seat, stop),
    )
    for row in exams:
        fallback = utc_timestamp(row['started'])
        questions = json.loads(row['questions'])
        exam_label = RANDOM_LABEL if len(questions) == RANDOM_SIZE else MIXED_LABEL
        for question, answer in zip(questions, json.loads(row['answers'])):
            if not include(answer, fallback):
                continue
            count_answer(metrics[exam_label], answer)
            label = question.get('title')
            if exam_label == MIXED_LABEL and label in mixed:
                count_answer(mixed[label], answer)

    rows = [summarize(label, metric) for label, metric in metrics.items()]
    strong = sorted((row for row in rows if row['level'] == '本週強項'), key=lambda r: -r['rate'])
    needs_review = sorted((row for row in rows if row['level'] == '優先加強'), key=lambda r: r['rate'])
    interrupted = sorted(
        (row for row in rows if row['timeout'] or row['skipped']),
        key=lambda r: -(r['timeout'] + r['skipped']),
    )
    return {
        'rows': rows, 'mixed': [summarize(label, metric) for label, metric in mixed.items()],
        'strong': strong, 'review': needs_review, 'interrupted': interrupted,
        'answered': sum(row['answered'] for row in rows),
        'correct': sum(row['correct'] for row in rows),
        'estimated': estimated, 'advice': ADVICE,
    }


LEADERBOARD_RATE = 75


def weekly_leaderboard(db, friday, zone, now, seat_limit, questions_per_stage):
    """Rank completed assessments by total correct questions, not mean attempt scores."""
    start = datetime.combine(friday, time.min, zone).timestamp()
    stop = datetime.combine(friday + timedelta(days=7), time.min, zone).timestamp()
    totals = {}

    def completed_at(answers, fallback):
        return max((a['answered_at'] for a in answers if a.get('answered_at') is not None),
                   default=fallback)

    def record(seat, answers, size, at):
        if not start <= at < stop or at > now:
            return
        row = totals.setdefault(seat, dict(seat=seat, correct=0, total=0, tests=0))
        row['correct'] += sum(bool(a.get('correct')) for a in answers)
        row['total'] += size
        row['tests'] += 1

    for run in db.execute(
        "SELECT seat, started, answers FROM runs WHERE seat BETWEEN 1 AND ? "
        "AND started < datetime(?, 'unixepoch')", (seat_limit, stop),
    ):
        answers = json.loads(run['answers'])
        for skill in SKILLS:
            items = [answers.get(f'{skill}-{i}') for i in range(questions_per_stage)]
            if all(a is not None for a in items):
                record(run['seat'], items, questions_per_stage,
                       completed_at(items, utc_timestamp(run['started'])))

    for row in db.execute(
        'SELECT s.seat, s.started, r.answers, r.updated FROM sentence_sessions s '
        'JOIN sentence_results r ON r.session_id=s.id '
        'WHERE s.seat BETWEEN 1 AND ? AND s.started<?', (seat_limit, stop),
    ):
        items = json.loads(row['answers'])
        if len(items) == QUESTION_COUNT and all(a.get('value') or a.get('correct') for a in items):
            record(row['seat'], items, QUESTION_COUNT, completed_at(items, utc_timestamp(row['updated'])))

    for exam in db.execute(
        "SELECT seat, started, deadline, questions, answers FROM mixed_exams "
        "WHERE seat BETWEEN 1 AND ? AND started < datetime(?, 'unixepoch')", (seat_limit, stop),
    ):
        items = json.loads(exam['answers'])
        size = len(json.loads(exam['questions']))
        if len(items) == size:
            at = completed_at(items, utc_timestamp(exam['started']))
        elif items and exam['deadline'] and exam['deadline'] <= now:
            at = exam['deadline']
        else:
            continue
        record(exam['seat'], items, size, at)

    rows = [r for r in totals.values() if r['correct'] * 100 >= LEADERBOARD_RATE * r['total']]
    def priority(row):
        return (Fraction(row['correct'], row['total']), row['tests'])
    rows.sort(key=lambda r: (-priority(r)[0], -r['tests'], r['seat']))
    previous = None
    for index, row in enumerate(rows, 1):
        key = priority(row)
        if key != previous:
            rank = index
        previous = key
        row['rank'] = rank
        row['rate'] = float(key[0] * 100)
    return rows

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

ADVICE.update({'L6 ' + label: ADVICE[label] for label in (*SKILLS.values(), *STAGE_NAMES, MIXED_LABEL, RANDOM_LABEL)})
ADVICE['L6 寫作'] = ADVICE['書寫']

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
    lesson_labels = (*SKILLS.values(), *STAGE_NAMES)
    metrics = {label: new_metric() for label in (*lesson_labels, MIXED_LABEL, RANDOM_LABEL,
                                                 *('L6 ' + label for label in (*lesson_labels, MIXED_LABEL, RANDOM_LABEL)))}
    mixed = {label: new_metric() for label in (*lesson_labels, *('L6 ' + label for label in lesson_labels))}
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
        'SELECT s.started, s.lesson, r.stage, r.answers FROM sentence_sessions s '
        'JOIN sentence_results r ON r.session_id=s.id WHERE s.seat=? AND s.started<?', (seat, stop),
    )
    for row in sentences:
        label = STAGE_NAMES[row['stage']]
        if row['lesson'] == 6:
            label = 'L6 ' + label
        for answer in json.loads(row['answers']):
            if (answer.get('value') or answer.get('correct')) and include(answer, row['started']):
                count_answer(metrics[label], answer)

    exams = db.execute(
        "SELECT started, lesson, questions, answers FROM mixed_exams WHERE seat=? AND started < datetime(?, 'unixepoch')",
        (seat, stop),
    )
    for row in exams:
        fallback = utc_timestamp(row['started'])
        questions = json.loads(row['questions'])
        exam_label = RANDOM_LABEL if len(questions) == RANDOM_SIZE else MIXED_LABEL
        mixed_mode = exam_label == MIXED_LABEL
        prefix = 'L6 ' if row['lesson'] == 6 else ''
        for question, answer in zip(questions, json.loads(row['answers'])):
            if not include(answer, fallback):
                continue
            count_answer(metrics[prefix + exam_label], answer)
            title = question.get('title') or ''
            label = prefix + ('書寫' if title == '寫作' else title)
            if mixed_mode and label in mixed:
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
    """Rank each lesson independently using its latest completed results."""
    start = datetime.combine(friday, time.min, zone).timestamp()
    stop = datetime.combine(friday + timedelta(days=7), time.min, zone).timestamp()
    latest = {}
    sentence_keys = [(5, 'sentence', stage) for stage in range(len(STAGE_NAMES))]
    sections = {
        5: [[(5, skill)] for skill in SKILLS] + [sentence_keys, [(5, 'mixed')], [(5, 'random')]],
        6: [[(6, skill)] for skill in SKILLS],
    }
    required = {lesson: {key for section in groups for key in section}
                for lesson, groups in sections.items()}

    def completed_at(answers, fallback):
        return max((a['answered_at'] for a in answers if a.get('answered_at') is not None),
                   default=fallback)

    def record(seat, key, answers, size, at, order):
        if key not in required.get(key[0], ()) or not start <= at < stop or at > now:
            return
        items = latest.setdefault(seat, {})
        stamp = (at, order)
        if key not in items or stamp > items[key][0]:
            items[key] = (stamp, Fraction(100 * sum(bool(a.get('correct')) for a in answers), size))

    for run in db.execute(
        "SELECT rowid, seat, lesson, started, answers FROM runs WHERE seat BETWEEN 1 AND ? "
        "AND started < datetime(?, 'unixepoch')", (seat_limit, stop),
    ):
        answers = json.loads(run['answers'])
        for skill in SKILLS:
            items = [answers.get(f'{skill}-{i}') for i in range(questions_per_stage)]
            if all(a is not None for a in items):
                record(run['seat'], (run['lesson'], skill), items, questions_per_stage,
                       completed_at(items, utc_timestamp(run['started'])), run['rowid'])

    for row in db.execute(
        'SELECT r.rowid, s.seat, r.stage, r.answers, r.updated FROM sentence_sessions s '
        'JOIN sentence_results r ON r.session_id=s.id '
        'WHERE s.seat BETWEEN 1 AND ? AND s.started<? AND s.lesson=5', (seat_limit, stop),
    ):
        items = json.loads(row['answers'])
        if (len(items) == QUESTION_COUNT and all(a.get('value') or a.get('correct') for a in items)):
            record(row['seat'], (5, 'sentence', row['stage']), items, QUESTION_COUNT,
                   completed_at(items, utc_timestamp(row['updated'])), row['rowid'])

    for exam in db.execute(
        "SELECT rowid, seat, started, deadline, questions, answers FROM mixed_exams "
        "WHERE seat BETWEEN 1 AND ? AND started < datetime(?, 'unixepoch') AND lesson=5", (seat_limit, stop),
    ):
        items = json.loads(exam['answers'])
        size = len(json.loads(exam['questions']))
        if size not in (EXAM_SIZE, RANDOM_SIZE):
            continue
        if len(items) == size:
            at = completed_at(items, utc_timestamp(exam['started']))
        elif items and exam['deadline'] and exam['deadline'] <= now:
            at = exam['deadline']
        else:
            continue
        key = (5, 'random' if size == RANDOM_SIZE else 'mixed')
        record(exam['seat'], key, items, size, at, exam['rowid'])

    rankings = {}
    for lesson, groups in sections.items():
        scores = []
        for seat, items in latest.items():
            if not required[lesson].issubset(items):
                continue
            section_scores = [sum(items[key][1] for key in group) / len(group) for group in groups]
            score = sum(section_scores) / len(section_scores)
            if score >= LEADERBOARD_RATE:
                scores.append((score, seat))
        scores.sort(key=lambda item: (-item[0], item[1]))
        rows, previous = [], None
        for index, (score, seat) in enumerate(scores, 1):
            if score != previous:
                rank = index
            rows.append(dict(seat=seat, score=float(score), rank=rank))
            previous = score
        rankings[lesson] = rows
    return rankings

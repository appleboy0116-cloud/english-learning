import random

from lesson import WORDS
from sentence_scores import BANK, STAGE_NAMES, normalize_sentence, sentence_answer_key

EXAM_SIZE = 25
RANDOM_SIZE = 20
EXAM_SECONDS = 600
SKILLS = {'listen': '聽力', 'speak': '口說', 'read': '閱讀', 'write': '書寫'}


def make_exam(previous, size=EXAM_SIZE):
    if size not in (EXAM_SIZE, RANDOM_SIZE):
        raise ValueError("Invalid exam size")
    per_skill = 2 if size == RANDOM_SIZE else 3
    old_words = {q['source'] for q in previous if q['kind'] in SKILLS}
    words = iter(random.sample([i for i in range(len(WORDS)) if i not in old_words], per_skill * len(SKILLS)))
    meanings = sorted({word[1] for word in WORDS})
    questions = []
    for kind, title in SKILLS.items():
        for _ in range(per_skill):
            index = next(words)
            word, meaning, category, sentence = WORDS[index]
            question = {'kind': kind, 'title': title, 'source': index, 'expected': word}
            if kind in ('listen', 'read'):
                question['expected'] = meaning
                question['options'] = random.sample([m for m in meanings if m != meaning], 3) + [meaning]
                random.shuffle(question['options'])
            if kind == 'listen':
                question.update(prompt='聽到的英文是什麼意思？', audio=index, review=word)
            elif kind == 'speak':
                question.update(prompt=word, audio=index, lang='en')
            elif kind == 'read':
                question.update(prompt=sentence, lang='en')
            else:
                question['prompt'] = f'{meaning}（{category}）'
            questions.append(question)
    used = {q['source'] for q in previous if q['kind'] not in SKILLS}
    shorter = set(random.sample(range(len(STAGE_NAMES)), 3 if size == RANDOM_SIZE else 2))
    for stage, title in enumerate(STAGE_NAMES):
        pool = [i for i in BANK['stages'][stage]['ids'] if i not in used]
        for index in random.sample(pool, 2 if stage in shorter else 3):
            used.add(index)
            prompt, expected, alternatives = sentence_answer_key(stage, index)
            kind = 'choice' if stage == 1 else 'order' if stage == 4 else 'sentence'
            question = dict(kind=kind, title=title, source=index, prompt=prompt,
                            expected=expected, alternatives=alternatives)
            if stage == 0:
                question['hint'] = BANK['material'][index][4]
            if stage == 1:
                question['options'] = [expected, *BANK['material'][index][3]]
                random.shuffle(question['options'])
            if stage == 4:
                parts = expected.split()
                question['parts'] = random.sample(parts, len(parts))
                if len(parts) > 1 and question['parts'] == parts:
                    question['parts'].append(question['parts'].pop(0))
            questions.append(question)
    random.shuffle(questions)
    return questions


def public_question(question):
    return {key: value for key, value in question.items()
            if key not in {'expected', 'alternatives', 'source', 'review'}}


def answer_exam_question(question, value, normalize_word):
    if not value:
        return False
    expected = question['expected']
    if question['kind'] not in SKILLS:
        return normalize_sentence(value) in {
            normalize_sentence(option) for option in [expected, *question['alternatives']]
        }
    accepted = {normalize_word(expected)}
    if expected == 'everyone':
        accepted.add('everybody')
    if question['kind'] == 'speak':
        accepted |= {' '.join(spelling) for spelling in accepted if spelling in ('am', 'pm')}
    return normalize_word(value) in accepted


def exam_details(questions, answers):
    return [{
        'title': question['title'],
        'prompt': question['prompt'].replace('<', '').replace('>', '')
                  + (' ｜ ' + question['review'] if 'review' in question else ''),
        'expected': question['expected'],
        **(answers[index] if index < len(answers) else {'value': '', 'correct': False}),
    } for index, question in enumerate(questions)]

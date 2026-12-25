"""Shared question data and grading for recorded sentence practice."""
import json
import re
import unicodedata
from pathlib import Path

QUESTION_COUNT = 5
DURATION_SECONDS = 15 * 60
BANK_TAG = '<script id="sentence-bank" type="application/json">'
BANK = json.loads(
    Path(__file__).with_name('static').joinpath('sentences.html').read_text(encoding='utf-8')
    .split(BANK_TAG, 1)[1].split('</script>', 1)[0]
)
STAGE_NAMES = [stage['name'] for stage in BANK['stages']]
LESSON_BANKS = {
    5: BANK,
    6: json.loads(Path(__file__).with_name('static').joinpath('sentence-bank-6.json').read_text(encoding='utf-8')),
}
CONTRACTIONS = {
    "i'm": "i am", "it's": "it is", "isn't": "is not",
    "what's": "what is", "she's": "she is", "let's": "let us",
    "there's": "there is", "aren't": "are not",
}
NUMBER_WORDS = {
    word: str(number) for number, word in enumerate(
        'zero one two three four five six seven eight nine ten eleven twelve'.split()
    )
}
NUMBER_WORDS['twenty'] = '20'


def normalize_sentence(value):
    value = unicodedata.normalize('NFKC', value.lower()).replace('’', "'").replace('‘', "'")
    value = re.sub(r'\b([ap])\s*\.\s*m\.?\b\.?', r'\1m', value)
    value = re.sub(r"\b(i'm|it's|isn't|what's|she's|let's|there's|aren't)\b",
                   lambda match: CONTRACTIONS[match[0]], value)
    value = re.sub(r'\b(' + '|'.join(NUMBER_WORDS) + r')\b',
                   lambda match: NUMBER_WORDS[match[0]], value)
    value = re.sub(r'\b(\d{1,2})\s*:\s*(\d\d)\b',
                   lambda match: match[1] if match[2] == '00' else f'{match[1]} {match[2]}', value)
    return ' '.join(''.join(char for char in value if char.isalnum() or char.isspace()).split())


def grade_sentence_round(stage, question_ids, values, lesson=5):
    bank = LESSON_BANKS[lesson]
    if (not isinstance(question_ids, list) or len(question_ids) != QUESTION_COUNT
            or any(type(question) is not int or question not in bank['stages'][stage]['ids']
                   for question in question_ids)
            or len(set(question_ids)) != QUESTION_COUNT
            or not isinstance(values, list) or not 1 <= len(values) <= QUESTION_COUNT
            or any(not isinstance(value, str) or not value.strip() or len(value) > 250
                   for value in values)):
        raise ValueError('Invalid sentence answers')
    results = []
    for position, question in enumerate(question_ids):
        prompt, expected, alternatives = sentence_answer_key(stage, question, lesson)
        value = values[position] if position < len(values) else ''
        results.append({
            'prompt': prompt, 'expected': expected, 'value': value,
            'correct': bool(value) and normalize_sentence(value) in {
                normalize_sentence(option) for option in [expected, *alternatives]
            },
        })
    return results


def sentence_answer_key(stage, question, lesson=5):
    bank = LESSON_BANKS[lesson]
    english, chinese, target, _, _, situation = bank['material'][question]
    expected = target if stage in (1, 2) else english
    alternatives = bank['alternatives'].get(str(question), []) if stage == 3 else []
    prompt = situation if stage == 3 else chinese
    if stage in (1, 2):
        prompt += ' ｜ ' + english.replace(target, '___', 1)
    return prompt, expected, alternatives

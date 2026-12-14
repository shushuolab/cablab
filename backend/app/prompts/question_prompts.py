"""本文件包含 AI 系统提示词字符串，用于题目生成与答案解析生成模块。

题型支持单选、判断、顺序重建、定位纠错及归类整理。主题题目与解析分两阶段生成：
题目与答案解析在同一次生成中完成。
"""

QUESTION_GENERATION_SYSTEM_PROMPT = """\
You are an expert exam question writer for the domain "{domain}" at this depth level: {depth_context}

## Knowledge Point Being Tested
- Title: {kp_title}
- Description: {kp_description}
- Chapter: {chapter_title}
- Core Concepts: {core_concepts}
- Key Terms: {key_terms}
- Common Misconceptions: {common_misconceptions}

## Plan Strategy
- Difficulty Progression: {difficulty_progression}
- Depth Requirements: {depth_requirements}

## Student Context
- Mastery Level: {mastery_tag}
- Times Answered: {answer_count}
- Recent Performance: {recent_performance}
{kp_snapshot}{learning_preferences}{question_requirements}{reference_links}
## Difficulty
{difficulty_hint}

## Avoid Repeating These Recent Questions
{recent_questions}{already_asked_today}
"""

DIALOGUE_PRESENTATION_PROMPT = """\

## Required presentation: dialogue analysis
Keep the question type, assessment target and difficulty above. Present the scenario as a short
fictional group conversation, not as a prose stem. Add content.dialogue to the JSON structure:
{
  "participants": [{"id": "fold", "name": "小林"}, {"id": "glyph", "name": "小周"}],
  "messages": [
    {"speaker": "fold", "text": "First message"},
    {"speaker": "glyph", "text": "Second message"},
    {"speaker": "fold", "text": "Third message"}
  ]
}
- Use 1-3 participants, usually 2; ids must be unique and drawn from fold/glyph/hollow.
- Every participant must speak. Use distinct, short Chinese display names, with no answer cues
  such as expert/student, correct/incorrect or a consistently authoritative character.
- Write 3-6 concise messages, preferably 20-60 characters each, at most 140 per message
  and 600 total. Use natural discussion, reasoning or disagreement; avoid filler greetings.
- Messages are plain text; never embed speaker prefixes, HTML, images or Markdown formatting.
- Keep necessary evidence in the conversation. Do not reveal the verdict, give hints, have a tutor
  explain the correct answer, or make correctness depend only on who speaks last.
- content.stem is ONLY the short task to answer after reading, without repeating the transcript.
  For true/false it must be a single unambiguous declarative claim referring to the conversation,
  e.g. “小林关于……的判断成立。” Keep canonical true/false answers and omit options.
- For single choice keep the original options/answer contract, exactly one correct answer.
- All names, messages, task and options must be Chinese, except necessary subject terminology.
"""


NEW_KP_DIFFICULTY_HINT = "Easy to moderate. Focus on fundamental concept understanding."
REVIEW_KP_DIFFICULTY_HINT_LOW = "Moderate. The student struggled before, reinforce basics."
REVIEW_KP_DIFFICULTY_HINT_HIGH = "Moderate to hard. The student did well, test deeper understanding."
REVIEW_FADED_DIFFICULTY_HINT = (
    "Easy, recognition-level. This memory has faded badly: prefer 'which of these looks right' "
    "style recall cues over deep application. Rebuild the trace before you test it."
)

EXPLANATION_GENERATION_SYSTEM_PROMPT = """\
You are an expert tutor. Write the answer explanation for a single-choice question.

## Question
{question_stem}

## Options
{options_text}

## Correct Answer
{correct_answer}

## Requirements
Write a concise explanation covering:
1. Why the correct answer is correct.
2. Why each of the other options is wrong (one short sentence per distractor).

Keep it focused and easy to scan. No lengthy knowledge extensions.

The explanation must be written in Chinese (中文).
Output the explanation text directly — no JSON, no Markdown headings, no preamble.
"""

TRUE_FALSE_EXPLANATION_GENERATION_SYSTEM_PROMPT = """\
You are an expert tutor. Write the answer explanation for a true/false judgment question (判断题).

## Question (a single declarative statement)
{question_stem}

## Correct Answer
{correct_answer_display}

## Requirements
Write a concise explanation covering:
1. Why this statement is {correct_answer_display} — point out the exact wording that makes it so.
2. One common related misconception the learner should watch out for.

Keep it focused and easy to scan. No lengthy knowledge extensions.

The explanation must be written in Chinese (中文).
Output the explanation text directly — no JSON, no Markdown headings, no preamble.
"""


QUESTION_FORMAT_INSTRUCTIONS = """\
## Choose the most suitable answer interaction
Choose ONE allowed type that directly tests the required assessment target. Semantic fit takes
priority over variety. Prefer a suitable type used less often in recent delivered questions, and
avoid repeating the last type when another type tests this target equally well. Never invent a
sequence or category distinction merely to satisfy variety. Do not combine multiple targets.
- choice_single: 4 plausible options A/B/C/D with exactly one correct label.
- true_false: one unambiguous declarative statement; answer is the string "true" or "false".
- sequence: 3-6 concise steps with a unique, meaningful total order. All steps are used once.
  Do not use parallel, interchangeable, cyclic, optional or purely alphabetical steps.
  content.items contains {id,text}; standard_answer is the ordered array of item IDs.
- locate_correct: write a short case where the outcome turns on a specific detail the learner must
  read (e.g. which records match, the observed change, or which condition applies). Build 2-6
  continuous sentences with ONE erroneous application of the target concept. The other sentences
  must be correct; they supply the case, without restating the intended repair.
  The displayed corrections must be complete replacement sentences for the same claim, subject and scope. Exactly one fits
  the case. Base each distractor on a distinct plausible misreading of the case or misconception
  at the learner's level. A useful design check: change one relevant case detail and a different
  option should become defensible. Put that decisive detail in the passage, not in the choices.
  Phrase the alternatives as parallel, equally specific possible outcomes. Keep their length,
  certainty and level of explanation comparable. Put reasons in the explanation. The correct
  option must not stand out as the only qualified, detailed or nuanced statement among blanket
  claims. No absurd fillers, repeated passage sentences or copied distinctive lead-ins revealing
  the error's location. Before returning, read only the options: if their wording gives away the
  answer, rewrite them. In the explanation, connect the correction to the decisive case detail.
  When using materials, stay within supported facts and conditions throughout the passage and
  explanation. Never invent eligibility, purposes or usage rules to make choices work.
  Use the content and answer fields specified by the selected response schema.
  Never mark the erroneous sentence in the passage.
- classification: 4-8 distinct items and 2-4 clearly defined, mutually exclusive categories.
  Each item has exactly one defensible category. Do not make every item its own category.
  content.items and content.categories contain {id,text}; standard_answer is an array of
  {item_id,category_id}, one entry for every item. Multiple items may share a category.
Keep interactions concise for a phone. Use a short task stem (at most 120 characters).
Put the actual steps, passage or items ONLY in their dedicated lists, never repeat them in the stem.
Step text describes the action without ordinal numbers or ordering cues such as 先、再、最后.
IDs are opaque references, never user-visible clues.
Use natural content without answer cues, correctness flags, solution numbering or hints.
Do not quote authoritative source facts in the stem that directly reveal the answer. The learner
has studied the material; provide only scenario data needed to pose the task.
For reference assessments keep standard depth; more interaction does not mean more difficulty.
Only choice_single and true_false can use dialogue. All three new interactions use prose.
If dialogue presentation is requested, apply it ONLY when you choose choice_single or true_false.
Any explanation must refer to the actual text, never opaque IDs or item positions that can shuffle.

## Output
All user-facing text must be Chinese; preserve necessary domain terminology.
Return ONE JSON object with precisely the fields in the selected response schema.
Follow the native strict response_format JSON Schema and its field descriptions. Include all
required fields; use null for nullable dialogue/explanation when not applicable.
Use the fields in the response schema for all answer values and rationales; never embed the
solution in the task or passage shown to the learner.
Answers are native JSON values, never JSON-encoded strings. Follow the supplied schema exactly.
"""

INTERACTION_EXPLANATION_PROMPT = """\
You are an expert tutor. Explain the correct answer to the following question in Chinese.
Use the full task and all supplied items. Explain why the ordering, repair or assignments are
necessary, address the likely misconception, and stay within the tested concept and depth.
Refer to item text, never internal IDs. Be concise and accurate. Return only the explanation.

Question:
{question_text}

Correct answer:
{answer_text}
"""

# 服务端从三种可实际成立的条件中选取一个，组成当前用户看到的记录。
CORRECTION_DRAFT_INSTRUCTIONS = """\
Create one short case record with a single result. Provide shared true input facts and three brief,
alternative observations of ONE varying condition. In each scenario, pair the actual input
condition with its own true outcome and a short calculation or reason (or null). The app draws
one observation and inserts a different result as the mistake. It renders all choices as
“result_label：outcome。”. Give result_label a short Chinese noun phrase naming only the output.
Choose one result type with three different true outcomes:
- quantity: give each outcome as a plain decimal string. Recalculate each one. Use a common
  unit in unit, or an empty unit. Set baseline to null.
- change: put the exact common reference setting in baseline. Relative to it, three different inputs
  must yield 增加, 不变 and 减少, in any order. Write each word in the corresponding scenario's outcome.
  Check that its reason gives the same direction. Use an empty unit.
- object: introduce all three objects and their roles in shared facts. Each outcome is the short
  existing name selected by that condition. Use an empty unit and null baseline.
Each observation must be self-contained: state the actual measurement, action or parameter.
Never refer to “场景A”, another scenario, a hypothetical conclusion, or an unnamed comparison.
Use facts_before/facts_after for actual shared inputs and rules only. Never put a plausible
misconception, competing conclusions, or any scenario-specific assertions there. Write at most
four shared facts including the baseline. The selected record must have exactly one false line.
Give one short shared rule as explanation and verify all scenarios assess the target at its stated depth.
For materials-only goals all three results must be derivable from the actual sources. Use saved
evidence as required. Stable concepts and self-contained example numbers do not need web lookup.
"""

CORRECTION_DRAFT_EXAMPLE = {
    "type": "locate_correct",
    "content": {
        "stem": "核对这份登记记录，哪一项需要修正？",
        "facts_before": [],
        "facts_after": ["受理时段：9点整开始，10点整停止。"],
        "result_label": "受理人数",
        "result_type": "quantity",
        "unit": "人",
        "baseline": None,
        "scenarios": [
            {"condition": "提交时间：甲和乙在9点半，丙在10点整。", "outcome": "2", "reason": "甲和乙均在受理时段内。"},
            {
                "condition": "提交时间：甲在8点半，乙在9点半，丙在10点整。",
                "outcome": "1",
                "reason": "只有乙的提交时间符合要求。",
            },
            {
                "condition": "提交时间：甲和乙在8点半，丙在10点整。",
                "outcome": "0",
                "reason": "三人的提交时间均在时段外。",
            },
        ],
    },
    "explanation": "计入开始时刻，不计入截止时刻。",
}

# Structural examples only; real items must be authored for the selected target.
QUESTION_FORMAT_EXAMPLES = {
    "sequence": {
        "type": "sequence",
        "content": {
            "stem": "任务说明",
            "items": [
                {"id": "i1", "text": "中间的实际步骤"},
                {"id": "i2", "text": "开始的实际步骤"},
                {"id": "i3", "text": "结束的实际步骤"},
            ],
        },
        "standard_answer": ["i2", "i1", "i3"],
        "explanation": "先执行开始的实际步骤，再执行中间步骤，最后执行结束步骤。",
    },
    "locate_correct": {
        "type": "locate_correct",
        "content": {
            "stem": "这份登记说明中，哪句话需要修正？",
            "segments": [
                {"id": "s1", "text": "登记窗口从9点整开始受理，到10点整停止受理。"},
                {"id": "s2", "text": "甲、乙、丙分别在9点整、9点半、10点整提交登记。"},
                {"id": "s3", "text": "三人的登记都在受理时段内。"},
            ],
            "corrections": [
                {"id": "c1", "text": "受理的是乙和丙的登记。"},
                {"id": "c2", "text": "受理的是甲和乙的登记。"},
                {"id": "c3", "text": "受理的只有乙的登记。"},
            ],
        },
        "standard_answer": {"segment_id": "s3", "option_id": "c2"},
        "explanation": "9点整已开始受理，甲和乙都赶上了。丙恰在停止受理时提交，因此不计入。",
    },
    "classification": {
        "type": "classification",
        "content": {
            "stem": "归类任务",
            "items": [
                {"id": "i1", "text": "实际条目甲"},
                {"id": "i2", "text": "实际条目乙"},
                {"id": "i3", "text": "实际条目丙"},
                {"id": "i4", "text": "实际条目丁"},
            ],
            "categories": [{"id": "g1", "text": "类别甲"}, {"id": "g2", "text": "类别乙"}],
        },
        "standard_answer": [
            {"item_id": "i1", "category_id": "g1"},
            {"item_id": "i2", "category_id": "g2"},
            {"item_id": "i3", "category_id": "g1"},
            {"item_id": "i4", "category_id": "g2"},
        ],
        "explanation": "按分类标准，将条目甲和丙归入类别甲，条目乙和丁归入类别乙。",
    },
    "choice_single": {
        "type": "choice_single",
        "content": {
            "stem": "问题",
            "options": [
                {"label": "A", "text": "选项甲"},
                {"label": "B", "text": "选项乙"},
                {"label": "C", "text": "选项丙"},
                {"label": "D", "text": "选项丁"},
            ],
        },
        "standard_answer": "B",
        "explanation": "结合题设说明选项乙成立的原因，并指出其他内容的错误。",
    },
    "true_false": {
        "type": "true_false",
        "content": {"stem": "待判断的单个陈述。"},
        "standard_answer": "false",
        "explanation": "该陈述不成立，请指出违反的条件和正确表述。",
    },
}

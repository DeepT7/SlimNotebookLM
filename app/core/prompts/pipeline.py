"""Ingestion / evaluation pipeline prompts: cards, insights, condensation, judging."""

from ._render import _fill

# --------------------------------------------------------------------------- #
# Follow-up condensation (multi-turn)
CONDENSE_PROMPT = """Given the conversation so far and a follow-up question, rewrite the \
follow-up into a single, self-contained question that can be used to search a \
documentation index.
Keep the original language, all entities, and the full intent. Do not answer the \
question. Do not repeat or quote the follow-up question. If it is already \
self-contained, return it unchanged. If the follow-up is a brief acceptance or \
confirmation of an action or lookup offered in the assistant's previous turn, \
rewrite it into the full, self-contained request for that offered action.
Return ONLY the rewritten question, with no preamble, on one line.

Conversation:
__HISTORY__

Follow-up question: __QUESTION__

Standalone question:
"""


def build_condense_prompt(question: str, history_text: str) -> str:
    return _fill(CONDENSE_PROMPT, question=question, history=history_text)


# --------------------------------------------------------------------------- #
# Answer-level evaluation (LLM-as-judge)
JUDGE_PROMPT = """You are a strict evaluator of a retrieval-augmented QA system.
Score the ANSWER on three criteria, each an integer from 1 to 5.

1. faithfulness: every factual claim in the ANSWER is supported by the RETRIEVED CONTEXT.
   - 5 = fully supported; 1 = mostly invented / unsupported.
2. answer_relevance: the ANSWER directly and completely addresses the QUESTION.
   - 5 = on-topic and complete; 1 = off-topic or does not answer.
3. citation_accuracy: sources cited in the ANSWER actually support the claims attributed to them.
   - 5 = all citations correct; 1 = citations wrong; use 3 if no citations are present.

Respond with ONLY a flat JSON object with exactly these keys:
{"faithfulness": <int>, "faithfulness_reason": "<string>",
 "answer_relevance": <int>, "answer_relevance_reason": "<string>",
 "citation_accuracy": <int>, "citation_accuracy_reason": "<string>"}

QUESTION:
__QUESTION__

RETRIEVED CONTEXT:
__CONTEXT__

ANSWER:
__ANSWER__
"""


def build_judge_prompt(question: str, context: str, answer: str) -> str:
    return _fill(JUDGE_PROMPT, question=question, context=context, answer=answer)


# --------------------------------------------------------------------------- #
# Document Registry: a per-file "card" (title, summary, keywords/entities)
# Built once after indexing; lets a file be found by content. Caller truncates
# __TEXT__ (``CARD_SINGLE_PASS_CHARS``): a card is a lookup key, not an index.
DOCUMENT_CARD_PROMPT = """Create a compact "document card" for one file so it can be found later by what it talks about, even when a chunk never names the file.

File name: __FILE_NAME__

Document:
__TEXT__

Return ONLY a JSON object, no prose:
{"title": "<the document's real title, in its own language>",
 "summary": "<3-5 sentences: what it is about, main topics, key facts/numbers>",
 "keywords": ["<5-12 important entities/terms: product names, versions, years, projects, people>"]}

JSON:"""


def build_document_card_prompt(file_name: str, text: str) -> str:
    return _fill(DOCUMENT_CARD_PROMPT, file_name=file_name or "(unknown)", text=text)

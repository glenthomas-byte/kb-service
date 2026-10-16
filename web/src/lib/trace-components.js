// Plain-language guide to each backend component (names match prototype/kbtrace.py COMPONENTS).
export const COMPONENTS = {
  pipeline: {
    label: 'Stage',
    what: 'A grouping step: it runs the steps indented beneath it and reports their overall result.',
    read: 'Look at the steps inside it for the detail.',
  },
  entity_match: {
    label: 'Name matching',
    what: 'Looks for things already in memory (people, teams, tables, rules…) whose name or nickname appears in the text. Uses exact names, first-name prefixes ("Dev" ↔ "Devin") and fuzzy spelling.',
    read: 'Each candidate shows its score (100 = exact name) and why it matched. These candidates decide which stored facts are looked at next.',
  },
  entity_vectors: {
    label: 'Meaning search: things',
    what: 'Compares the meaning of the text with a numeric "embedding" of every stored thing, to find matches even when no name is written out.',
    read: 'Similarity runs 0–1; only hits at 0.6 or above are used — the notes list the ones ignored.',
  },
  graph: {
    label: 'Fact lookup',
    what: 'Reads the stored facts about the matched things, adds things one link away (e.g. a company → the people who work there), plus encounters and the messages the facts came from.',
    read: 'This is the "knowledge graph" material the AI sees. Ended facts and never-true facts are included and labelled so the AI can reason about time.',
  },
  keyword_index: {
    label: 'Keyword search: messages',
    what: 'Scores every passage of your original messages by the words it shares with the question (BM25 — rare words count more).',
    read: 'Higher bm25 = more shared rare words. Catches exact names like table names.',
  },
  passage_vectors: {
    label: 'Meaning search: messages',
    what: 'Scores passages of your original messages by meaning similarity to the question, so rewordings are found.',
    read: 'Similarity runs 0–1.',
  },
  fusion: {
    label: 'Combine rankings',
    what: 'Merges the keyword ranking and the meaning ranking into one list (reciprocal rank fusion): a passage near the top of either list rises.',
    read: 'keyword_rank / vector_rank show where each passage came from; blank = not in that list.',
  },
  reranker: {
    label: 'Re-rank',
    what: 'A small model running on this laptop reads the question together with each candidate passage and re-scores how well the passage answers it.',
    read: 'Higher rerank score = more relevant. "kept" passages are the ones sent to the AI.',
  },
  llm: {
    label: 'AI model',
    what: 'A call to the language model (Groq): the prompt is assembled from everything gathered above and the model returns structured output.',
    read: 'Shows the model used, tokens, the full prompt and the raw response — the exact input and output of the AI.',
  },
  store: {
    label: 'Memory store',
    what: 'Reads from or writes to the knowledge store (the saved things, facts, encounters and messages).',
    read: 'For captures: what was created or changed.',
  },
}

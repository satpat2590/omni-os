# Writing an exam

This is a shortened example with one question. Expand it to at least 20 distinct questions for a draw of 10.
Pass the complete object as `exam` to `atma_write_exam`. Atma checks it and answers with every problem; fix them all and
send it again with a new `request_id`.

```json
{
  "id": "amharic",
  "name": "Amharic",
  "language": "am",
  "node": "mental/languages",
  "note": "What this covers and what it leaves out.",
  "skills": [{"id": "greetings", "name": "Greetings", "node": "mental/languages", "strand": "vocabulary"}],
  "levels": [{"id": "level-1", "name": "First words", "description": "Greet someone and say thank you.",
              "draw": {"greetings": 10}}],
  "bank": {"level-1": {"greetings": [
    {"instruction": "Choose the meaning.", "target": true,
     "choices": [{"q": "ሰላም", "a": ["Hello", "Water", "House", "Bread"], "choices_target": false,
                  "why": "ሰላም (selam) means peace and is the everyday hello."}]}
  ]}}
}
```

- **node** is the closest existing Soul Tree node, such as `mental/languages` when the language has none.
- **strand** is one of script, vocabulary, grammar, reading, listening, speaking, writing, or knowledge (the
  default, for anything that isn't a language). List speaking and writing with `"tested": false`.
- **draw** is how many questions a level asks per skill. A level asks at least 10 in all. The bank needs at
  least 10 for each skill in each level, and at least twice what the level draws, so a retake differs.
- **choices**: four answers, the right one first. Atma shuffles them. `target` says the question is in the
  language being learned; `choices_target` says the same of the answers.
- Every answer is 1 to 200 characters of text.
- Atma sets the pass mark: 80% overall and 60% in every skill.

Good questions:

- Have exactly one right answer. A second defensible answer makes the question wrong.
- Use wrong answers a learner might really pick, about as long as the right one.
- Test what the level promises, not trivia. Go from easy to hard across levels.
- Use only facts you are sure of. Leave out what you can't check, and say so in `note`.

Before sending, answer every question yourself without looking at the key. Fix or drop any you miss.
Start with one level of one or two skills; add levels as the learner needs them. The same `id` makes a new
revision, and an exam already open keeps the questions it began with.

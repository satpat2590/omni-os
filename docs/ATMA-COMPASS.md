# Atma Compass

**Atma Compass** is Atma's read-only orientation and discovery engine over the Soul Tree. Given what a person has already practiced (or any node they inspect) and optional **Dharma Goals**, Compass answers two questions without writing to Dharma or hiding the rest of the tree:

1. **Where can I go next from what I already do?** (progression and adjacent craft)
2. **What else connects to this across the whole tree?** (cross-domain similarity to spark curiosity)

For the overall architecture and keeper boundaries, see [Atma architecture](ATMA-ARCHITECTURE.md#atma-compass-and-dharma-goals) and [Product requirements](PRODUCT.md#atma-compass-and-optional-goals).

## How it works

Compass pairs a frozen local `all-MiniLM-L6-v2` ONNX encoder (`ONNXTextEncoder`, with a deterministic zero-dependency `lexical_fallback` when no ONNX directory is present) with the Soul Tree's graph links (`parent`, siblings, `tag_dependencies`, `also_in`).

- **Zero training required:** Node embeddings are computed from each node's positive text (`node_positive_doc`) and cached in a local `.npz` index keyed by `(tree_id, content_hash, encoder_tag)`. Adding a node takes one forward pass; existing unchanged nodes are reused automatically.
- **Three discovery lenses + additive Goal Bridges:**
  - `progression`: directed `tag_dependencies` unlocks (1-hop and 2-hop) and deeper child branches.
  - `subspace_siblings`: same-parent siblings, `also_in` cross-links, and same-branch neighbors.
  - `cross_domain_sparks`: semantic neighbors and `also_in` / `tag_dependencies` links strictly outside your active L1 branches.
  - `goal_bridges`: additive stepping stones between completed nodes and active goal anchors (never filters out the three core lanes).
- **Read-only guarantee:** Compass never classifies tasks, never edits the Soul Tree, and never auto-creates Dharma tasks.

## Own tree, own Compass (custom Soul Tree YAML)

Because Compass requires **zero training**, any custom Soul Tree YAML works out of the box—without using the bundled `omni-soul-tree` or training any model:

1. **Validate your custom tree:**
   ```bash
   atma/bin/atma soul-tree validate --file path/to/my_tree.yaml --json
   ```
2. **Search nodes by free text:**
   ```bash
   atma/bin/atma tree compass search "sourdough fermentation" \
     --file path/to/my_tree.yaml \
     --nlp-dir .omni-local/nlp \
     --json
   ```
3. **Find cross-branch connections from a node:**
   ```bash
   atma/bin/atma tree compass similar mental/cooking/bread-baking \
     --cross-branch \
     --file path/to/my_tree.yaml \
     --json
   ```
4. **Explore all three lenses (with optional goal targets):**
   ```bash
   atma/bin/atma tree compass explore \
     --node mental/cooking/bread-baking \
     --goal mental/science/microbiology \
     --file path/to/my_tree.yaml \
     --json
   ```
5. **Find stepping-stone bridges directly:**
   ```bash
   atma/bin/atma tree compass bridge \
     --from mental/cooking/bread-baking \
     --to mental/science/microbiology \
     --file path/to/my_tree.yaml \
     --json
   ```
6. **Evaluate against a benchmark (optional):**
   ```bash
   atma/bin/atma tree compass eval \
     --file path/to/my_tree.yaml \
     --benchmark path/to/my_compass_benchmark.json \
     --json
   ```

### Which encoder runs

With `--nlp-dir`, Compass looks only in that directory. Without it, Compass uses the first directory holding `encoder.onnx` and `tokenizer.json` among:

1. `ATMA_NLP_DIR`
2. `ATMA_TEST_NLP_DIR`
3. `~/.cache/atma-bakeoff-nlp` (skipped when `ATMA_DISABLE_DEFAULT_NLP_CACHE=1`)

If none qualifies, or the ONNX model fails to load, Compass uses the built-in `lexical_fallback` encoder. Omitting `--nlp-dir` and leaving the variables unset therefore still selects ONNX on a machine with a populated default cache.

To force `lexical_fallback`, point `--nlp-dir` at a directory that does not exist:

```bash
atma/bin/atma tree compass search "sourdough fermentation" --nlp-dir /nonexistent/nlp --json
```

Check the `backend` field in the JSON output (`onnx` or `lexical_fallback`) to confirm which encoder ran. Set `ATMA_COMPASS_CACHE_DIR` (or `--cache-dir`) to control where the `.npz` embedding index is stored.

## Evaluation baseline

See the [2026-12-28 Compass baseline](benchmarks/compass-baseline-2026-12-28.md) for `atma tree compass eval` scores across all 80 curated cases.

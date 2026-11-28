"""Continuous refinement linter and scale diagnostics for Atma's Soul Tree.

Checks structural hygiene, example quality, contrastive rubric coverage, sibling and
cross-branch lexical collisions (TF-IDF cosine + normalized token Jaccard), and root balance.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Any, Mapping, Optional

from .schema import SoulNode, SoulTree, validate_tree

DEFAULT_MAX_DEPTH = 3
DEFAULT_MIN_EXAMPLES = 5
DEFAULT_DUP_JACCARD_THRESHOLD = 0.75
DEFAULT_CROSS_DUP_JACCARD_THRESHOLD = 0.80
DEFAULT_SIBLING_OVERLAP_THRESHOLD = 0.45
DEFAULT_CROSS_BRANCH_OVERLAP_THRESHOLD = 0.45
DEFAULT_MIN_ROOT_SHARE_PCT = 8.0
DEFAULT_MAX_ROOT_SHARE_PCT = 60.0

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "all",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "before",
        "by",
        "do",
        "doing",
        "for",
        "from",
        "get",
        "go",
        "going",
        "have",
        "how",
        "i",
        "in",
        "intend",
        "into",
        "is",
        "it",
        "learn",
        "make",
        "me",
        "my",
        "new",
        "of",
        "on",
        "or",
        "practice",
        "review",
        "session",
        "study",
        "take",
        "that",
        "the",
        "this",
        "to",
        "today",
        "up",
        "want",
        "week",
        "with",
        "work",
        "your",
    }
)


@dataclass(frozen=True)
class AuditFinding:
    severity: str  # "error" | "warning"
    code: str
    message: str
    node_id: Optional[str] = None
    peer_id: Optional[str] = None
    metric: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if self.node_id is not None:
            payload["node_id"] = self.node_id
        if self.peer_id is not None:
            payload["peer_id"] = self.peer_id
        if self.metric is not None:
            payload["metric"] = round(float(self.metric), 4)
        return payload


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.casefold().split())


def _light_stem(token: str) -> str:
    """Light suffix normalization so inflections like go/going or squat/squats align."""
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith("es") and not token.endswith(("ses", "xes", "zes")):
        return token[:-1]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _example_tokens(text: str) -> set[str]:
    raw = [_light_stem(tok) for tok in _TOKEN_RE.findall(text.casefold())]
    content = {tok for tok in raw if tok not in _STOPWORDS}
    return content or set(raw)


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _node_depth(node: SoulNode) -> int:
    """Depth below root category: top-level node `root/slug` has depth 1."""
    parts = [p for p in node.id.split("/") if p]
    return max(0, len(parts) - 1)


def _is_ancestor(a_id: str, b_id: str) -> bool:
    return b_id.startswith(a_id + "/") or a_id.startswith(b_id + "/")


def _node_semantic_tokens(node: SoulNode) -> list[str]:
    """Positive semantic tokens for overlap checks (excludes contrastive `excludes`)."""
    parts = [node.name, node.description, node.outcome, *node.includes, *node.examples]
    tokens: list[str] = []
    for text in parts:
        for tok in _TOKEN_RE.findall(text.casefold()):
            stemmed = _light_stem(tok)
            if len(stemmed) >= 2 and stemmed not in _STOPWORDS:
                tokens.append(stemmed)
    return tokens


def _build_tfidf_vectors(docs: dict[str, list[str]]) -> dict[str, dict[str, float]]:
    n_docs = len(docs)
    if n_docs == 0:
        return {}
    df: Counter[str] = Counter()
    for tokens in docs.values():
        for tok in set(tokens):
            df[tok] += 1

    vectors: dict[str, dict[str, float]] = {}
    for doc_id, tokens in docs.items():
        if not tokens:
            vectors[doc_id] = {}
            continue
        tf = Counter(tokens)
        vec: dict[str, float] = {}
        norm_sq = 0.0
        for tok, count in tf.items():
            idf = math.log((1.0 + n_docs) / (1.0 + df[tok])) + 1.0
            weight = (1.0 + math.log(count)) * idf
            vec[tok] = weight
            norm_sq += weight * weight
        norm = math.sqrt(norm_sq) or 1.0
        vectors[doc_id] = {tok: w / norm for tok, w in vec.items()}
    return vectors


def _cosine(vec_a: dict[str, float], vec_b: dict[str, float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    if len(vec_a) > len(vec_b):
        vec_a, vec_b = vec_b, vec_a
    return sum(w * vec_b.get(tok, 0.0) for tok, w in vec_a.items())


def _has_root_description(root_descriptions: Mapping[str, Any], root: str) -> bool:
    val = root_descriptions.get(root)
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, Mapping):
        desc = val.get("description")
        return isinstance(desc, str) and bool(desc.strip())
    return False


def audit_tree(
    tree: SoulTree,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    min_examples: int = DEFAULT_MIN_EXAMPLES,
    dup_jaccard_threshold: float = DEFAULT_DUP_JACCARD_THRESHOLD,
    cross_dup_jaccard_threshold: float = DEFAULT_CROSS_DUP_JACCARD_THRESHOLD,
    sibling_overlap_threshold: float = DEFAULT_SIBLING_OVERLAP_THRESHOLD,
    cross_branch_overlap_threshold: float = DEFAULT_CROSS_BRANCH_OVERLAP_THRESHOLD,
    min_root_share_pct: float = DEFAULT_MIN_ROOT_SHARE_PCT,
    max_root_share_pct: float = DEFAULT_MAX_ROOT_SHARE_PCT,
    top_overlaps: int = 10,
) -> dict[str, Any]:
    """Audit a SoulTree for structural hygiene, example quality, rubrics, collisions, and balance."""
    errors: list[AuditFinding] = []
    warnings: list[AuditFinding] = []

    # 0. Schema invariants
    for schema_err in validate_tree(tree):
        errors.append(AuditFinding("error", "schema_invalid", schema_err))

    ordered = tree.sorted_nodes()
    children_by_parent: dict[str, list[SoulNode]] = {}
    for node in ordered:
        if node.parent is not None:
            children_by_parent.setdefault(node.parent, []).append(node)

    # (a) Max depth & zero 1-child degenerate chains
    depth_dist: Counter[int] = Counter()
    observed_max_depth = 0
    for node in ordered:
        depth = _node_depth(node)
        depth_dist[depth] += 1
        if depth > observed_max_depth:
            observed_max_depth = depth
        if depth > max_depth:
            errors.append(
                AuditFinding(
                    "error",
                    "max_depth_exceeded",
                    f"Node {node.id!r} has depth {depth} (max allowed: {max_depth}).",
                    node_id=node.id,
                    metric=float(depth),
                )
            )
        kids = children_by_parent.get(node.id, [])
        if len(kids) == 1:
            errors.append(
                AuditFinding(
                    "error",
                    "single_child_chain",
                    f"Node {node.id!r} has a degenerate 1-child chain ({kids[0].id!r}); fold or add >= 2 children.",
                    node_id=node.id,
                    peer_id=kids[0].id,
                    metric=1.0,
                )
            )

    # (b) Example count >= min_examples & duplicate / near-duplicate detection
    global_examples: dict[str, str] = {}
    example_records: list[tuple[str, str, set[str]]] = []
    example_counts: list[int] = []
    for node in ordered:
        ex_count = len(node.examples)
        example_counts.append(ex_count)
        if ex_count < min_examples:
            errors.append(
                AuditFinding(
                    "error",
                    "too_few_examples",
                    f"Node {node.id!r} has {ex_count} example(s); minimum required is {min_examples}.",
                    node_id=node.id,
                    metric=float(ex_count),
                )
            )
        seen_local: dict[str, str] = {}
        local_tokens: list[tuple[str, set[str]]] = []
        for ex in node.examples:
            norm = _normalize_whitespace(ex)
            toks = _example_tokens(ex)
            if norm in seen_local:
                errors.append(
                    AuditFinding(
                        "error",
                        "duplicate_example",
                        f"Node {node.id!r} has duplicate example {ex!r}.",
                        node_id=node.id,
                        metric=1.0,
                    )
                )
            else:
                for prev_ex, prev_toks in local_tokens:
                    sim = _jaccard(toks, prev_toks)
                    if sim >= dup_jaccard_threshold:
                        errors.append(
                            AuditFinding(
                                "error",
                                "near_duplicate_example",
                                f"Node {node.id!r} has near-duplicate examples {prev_ex!r} and {ex!r} (Jaccard={sim:.2f}).",
                                node_id=node.id,
                                metric=sim,
                            )
                        )
                seen_local[norm] = ex
                local_tokens.append((ex, toks))

            if norm in global_examples and global_examples[norm] != node.id:
                errors.append(
                    AuditFinding(
                        "error",
                        "duplicate_example_cross_node",
                        f"Example {ex!r} is duplicated across {global_examples[norm]!r} and {node.id!r}.",
                        node_id=node.id,
                        peer_id=global_examples[norm],
                        metric=1.0,
                    )
                )
            else:
                global_examples[norm] = node.id
            example_records.append((node.id, ex, toks))

    # Cross-node near-duplicate example check
    for i in range(len(example_records)):
        nid_a, ex_a, toks_a = example_records[i]
        if len(toks_a) < 2:
            continue
        for j in range(i + 1, len(example_records)):
            nid_b, ex_b, toks_b = example_records[j]
            if nid_a == nid_b or len(toks_b) < 2:
                continue
            if _normalize_whitespace(ex_a) == _normalize_whitespace(ex_b):
                continue  # already reported as exact duplicate
            sim = _jaccard(toks_a, toks_b)
            if sim >= cross_dup_jaccard_threshold:
                warnings.append(
                    AuditFinding(
                        "warning",
                        "near_duplicate_example_cross_node",
                        f"Near-duplicate examples across {nid_a!r} ({ex_a!r}) and {nid_b!r} ({ex_b!r}) (Jaccard={sim:.2f}).",
                        node_id=nid_a,
                        peer_id=nid_b,
                        metric=sim,
                    )
                )

    # (c) Missing root_descriptions, includes, excludes rubrics
    roots_with_desc = 0
    for root in tree.roots:
        if _has_root_description(tree.root_descriptions, root):
            roots_with_desc += 1
        else:
            errors.append(
                AuditFinding(
                    "error",
                    "missing_root_description",
                    f"Root {root!r} is missing a top-level root_descriptions entry.",
                    node_id=root,
                )
            )

    nodes_with_includes = 0
    nodes_with_excludes = 0
    for node in ordered:
        if node.includes:
            nodes_with_includes += 1
        else:
            errors.append(
                AuditFinding(
                    "error",
                    "missing_includes",
                    f"Node {node.id!r} is missing contrastive 'includes' rubric items.",
                    node_id=node.id,
                )
            )
        if node.excludes:
            nodes_with_excludes += 1
        else:
            errors.append(
                AuditFinding(
                    "error",
                    "missing_excludes",
                    f"Node {node.id!r} is missing contrastive 'excludes' rubric items.",
                    node_id=node.id,
                )
            )

    # (d) Sibling & cross-branch lexical overlap warnings (TF-IDF cosine + token Jaccard)
    docs = {node.id: _node_semantic_tokens(node) for node in ordered}
    token_sets = {nid: set(toks) for nid, toks in docs.items()}
    vectors = _build_tfidf_vectors(docs)

    sibling_pairs: list[dict[str, Any]] = []
    cross_branch_pairs: list[dict[str, Any]] = []
    for i in range(len(ordered)):
        a = ordered[i]
        for j in range(i + 1, len(ordered)):
            b = ordered[j]
            if _is_ancestor(a.id, b.id):
                continue
            cos = _cosine(vectors[a.id], vectors[b.id])
            jac = _jaccard(token_sets[a.id], token_sets[b.id])
            if cos == 0.0 and jac == 0.0:
                continue
            pair_info = {
                "node_a": a.id,
                "node_b": b.id,
                "tfidf_cosine": round(cos, 4),
                "token_jaccard": round(jac, 4),
            }
            if a.category == b.category and a.parent == b.parent:
                sibling_pairs.append(pair_info)
                if cos >= sibling_overlap_threshold or jac >= sibling_overlap_threshold:
                    warnings.append(
                        AuditFinding(
                            "warning",
                            "sibling_lexical_overlap",
                            f"High sibling overlap between {a.id!r} and {b.id!r} "
                            f"(cosine={cos:.2f}, jaccard={jac:.2f}).",
                            node_id=a.id,
                            peer_id=b.id,
                            metric=max(cos, jac),
                        )
                    )
            else:
                cross_branch_pairs.append(pair_info)
                if cos >= cross_branch_overlap_threshold or jac >= cross_branch_overlap_threshold:
                    warnings.append(
                        AuditFinding(
                            "warning",
                            "cross_branch_lexical_overlap",
                            f"High cross-branch overlap between {a.id!r} and {b.id!r} "
                            f"(cosine={cos:.2f}, jaccard={jac:.2f}).",
                            node_id=a.id,
                            peer_id=b.id,
                            metric=max(cos, jac),
                        )
                    )

    sibling_pairs.sort(key=lambda p: (-max(p["tfidf_cosine"], p["token_jaccard"]), p["node_a"], p["node_b"]))
    cross_branch_pairs.sort(key=lambda p: (-max(p["tfidf_cosine"], p["token_jaccard"]), p["node_a"], p["node_b"]))

    # (e) Root balance report & node scale summary
    total_nodes = len(ordered)
    leaf_nodes = sum(1 for n in ordered if n.id not in children_by_parent)
    internal_nodes = total_nodes - leaf_nodes
    root_balance: dict[str, dict[str, Any]] = {}
    for root in tree.roots:
        r_nodes = [n for n in ordered if n.category == root]
        r_count = len(r_nodes)
        r_leaves = sum(1 for n in r_nodes if n.id not in children_by_parent)
        r_depth = max((_node_depth(n) for n in r_nodes), default=0)
        share_pct = round((100.0 * r_count / total_nodes), 2) if total_nodes else 0.0
        root_balance[root] = {
            "nodes": r_count,
            "leaves": r_leaves,
            "internal": r_count - r_leaves,
            "share_pct": share_pct,
            "max_depth": r_depth,
        }
        if total_nodes > 0 and len(tree.roots) >= 2:
            if share_pct < min_root_share_pct:
                warnings.append(
                    AuditFinding(
                        "warning",
                        "root_underrepresented",
                        f"Root {root!r} has only {r_count}/{total_nodes} nodes ({share_pct:.1f}% < {min_root_share_pct:.1f}%).",
                        node_id=root,
                        metric=share_pct,
                    )
                )
            elif share_pct > max_root_share_pct:
                warnings.append(
                    AuditFinding(
                        "warning",
                        "root_overrepresented",
                        f"Root {root!r} has {r_count}/{total_nodes} nodes ({share_pct:.1f}% > {max_root_share_pct:.1f}%).",
                        node_id=root,
                        metric=share_pct,
                    )
                )

    summary = {
        "tree": tree.name,
        "version": tree.version,
        "total_nodes": total_nodes,
        "leaf_nodes": leaf_nodes,
        "internal_nodes": internal_nodes,
        "max_depth": observed_max_depth,
        "depth_distribution": {str(k): v for k, v in sorted(depth_dist.items())},
        "examples_total": sum(example_counts),
        "examples_min": min(example_counts) if example_counts else 0,
        "examples_avg": round(sum(example_counts) / total_nodes, 2) if total_nodes else 0.0,
        "examples_max": max(example_counts) if example_counts else 0,
        "rubric_coverage": {
            "root_descriptions_pct": round(100.0 * roots_with_desc / len(tree.roots), 2) if tree.roots else 0.0,
            "includes_pct": round(100.0 * nodes_with_includes / total_nodes, 2) if total_nodes else 0.0,
            "excludes_pct": round(100.0 * nodes_with_excludes / total_nodes, 2) if total_nodes else 0.0,
        },
        "root_balance": root_balance,
    }

    return {
        "passed": len(errors) == 0,
        "strict_passed": len(errors) == 0 and len(warnings) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "summary": summary,
        "errors": [f.to_dict() for f in errors],
        "warnings": [f.to_dict() for f in warnings],
        "diagnostics": {
            "top_sibling_overlaps": sibling_pairs[:top_overlaps],
            "top_cross_branch_overlaps": cross_branch_pairs[:top_overlaps],
        },
    }


def render_audit_report(report: Mapping[str, Any], *, strict: bool = False) -> str:
    """Format an audit report for terminal display."""
    s = report["summary"]
    lines: list[str] = []
    ok = report["strict_passed"] if strict else report["passed"]
    status = "PASS" if ok else "FAIL"
    mode = " (strict)" if strict else ""
    lines.append(
        f"Soul Tree Audit [{status}{mode}]: {s['tree']} v{s['version']} "
        f"({s['total_nodes']} nodes: {s['leaf_nodes']} leaves, {s['internal_nodes']} internal; "
        f"max depth={s['max_depth']})"
    )
    depth_str = ", ".join(f"L{k}={v}" for k, v in s["depth_distribution"].items())
    lines.append(
        f"  Depth distribution: {depth_str} | "
        f"Examples: total={s['examples_total']} (min={s['examples_min']}, avg={s['examples_avg']}, max={s['examples_max']})"
    )
    rc = s["rubric_coverage"]
    lines.append(
        f"  Rubric coverage: root_descriptions={rc['root_descriptions_pct']}%, "
        f"includes={rc['includes_pct']}%, excludes={rc['excludes_pct']}%"
    )
    lines.append("  Root balance:")
    for root, info in s["root_balance"].items():
        lines.append(
            f"    - {root:<10} {info['nodes']:>3} nodes ({info['share_pct']:>5.1f}%), "
            f"{info['leaves']:>2} leaves, max depth L{info['max_depth']}"
        )

    lines.append(f"  Findings: {report['error_count']} error(s), {report['warning_count']} warning(s)")
    for err in report["errors"]:
        lines.append(f"    [ERROR:{err['code']}] {err['message']}")
    for warn in report["warnings"]:
        lines.append(f"    [WARN:{warn['code']}] {warn['message']}")

    top_sib = report.get("diagnostics", {}).get("top_sibling_overlaps", [])[:5]
    if top_sib:
        lines.append("  Closest sibling pairs:")
        for p in top_sib:
            lines.append(
                f"    - {p['node_a']} <-> {p['node_b']} "
                f"(cosine={p['tfidf_cosine']:.3f}, jaccard={p['token_jaccard']:.3f})"
            )

    top_cross = report.get("diagnostics", {}).get("top_cross_branch_overlaps", [])[:5]
    if top_cross:
        lines.append("  Closest cross-branch pairs:")
        for p in top_cross:
            lines.append(
                f"    - {p['node_a']} <-> {p['node_b']} "
                f"(cosine={p['tfidf_cosine']:.3f}, jaccard={p['token_jaccard']:.3f})"
            )

    return "\n".join(lines)

"""Swappable Soul Tree classification package (flat_fusion, ONNX, hierarchical, and decision backends)."""

from .backends import (
    Choice,
    DecisionModelScorer,
    LLMBranchScorer,
    LevelScorer,
    LocalHybridScorer,
    detect_abstention_signal,
)
from .base import (
    DEFAULT_TREE_PATH,
    ClassificationResult,
    DrillStep,
    SoulTreeClassifier,
    SoulTreeView,
    TreeNode,
    describe_classifiers,
    get_classifier,
    list_classifiers,
    register_classifier,
)
from .hierarchical import HierarchicalClassifier, remap_tasks

__all__ = [
    "Choice",
    "ClassificationResult",
    "DEFAULT_TREE_PATH",
    "DecisionModelScorer",
    "DrillStep",
    "HierarchicalClassifier",
    "LLMBranchScorer",
    "LevelScorer",
    "LocalHybridScorer",
    "SoulTreeClassifier",
    "SoulTreeView",
    "TreeNode",
    "describe_classifiers",
    "detect_abstention_signal",
    "get_classifier",
    "list_classifiers",
    "register_classifier",
    "remap_tasks",
]

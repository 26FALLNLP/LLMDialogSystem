# Dialogue generator decision

**Decided 2026-11-28, before any test-split run.**

## Decision
The team keeps mixed dialogue generators instead of regenerating all text with Qwen:

| Scenarios | Dialogue text written by |
|---|---|
| SS- (55 files from 48 source scenarios) | qwen2.5:7b via Ollama (prompts v2/v3, seeds and model digest recorded, human-verified) |
| XX- (main), BB-, DK-, NP- | Claude |

Every scenario file records its generator in `text_source`; DK-, NP- and SS- files also in `evaluation_only.draft_info.generator`.

## How results are reported
Results are reported overall and split by generator (Qwen vs Claude). The split is a **check for same-family bias** (Claude being evaluated on text Claude wrote), not a planned experiment, and is not presented as one.

Split coverage: 47 of the 55 SS- files are in the test split (8 in dev).

## Limitation
Generator is confounded with author: every Qwen-generated dialogue was planned and reviewed by one team member, so any difference between the Qwen and Claude subsets may reflect that author's scenario design rather than the generator. The comparison can show whether a large same-family effect is plausible; it cannot isolate the generator's effect.

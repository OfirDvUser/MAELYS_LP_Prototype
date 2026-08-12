# Test Report — MAËLYS Ad-to-Experience Prototype

Run with: `python3 run_regression.py` (see [README.md](README.md) for setup). All tests below ran
against this build on the current codebase using `fastapi.testclient.TestClient` (in-process,
no separate server needed) plus one live end-to-end pass against the real running app for the
arbitrary-video acceptance test.

## Summary

| # | Test | Result |
|---|------|--------|
| A | 3 bundled videos → Ad DNA → strategy → PageSpec | **PASS** |
| B | Human review override changes hero/sections/PageSpec | **PASS** |
| C | Validator BLOCKs a fabricated claim reference | **PASS** |
| D | Validator BLOCKs a TBYB offer with no grounded source | **PASS** |
| E | Deterministic runtime fallback, `ai_invoked=false` | **PASS** |
| F | Cold-start decision (no exact/same-angle history) | **PASS** |
| G | Bad file / oversized file / malformed provider response | **PASS** |
| H | Arbitrary unseen video via the real live Gemini path | **PASS** (credential-gated — see below) |

## Details

**A — Three bundled videos.** Same product (GET-TAUT), two different creatives (clinical/demo vs.
launch/offer) route to different primary strategies (`proof_first` vs `offer_first`), proving the
system is not `product → fixed landing page`. The clinical/demo video auto-paths
(`human_review_required=False`); the launch/offer and DREAMY offer/social videos both correctly
trigger human review because the synthetic evidence separation between candidates is low.

**B — Human override.** For every bundled video, selecting the alternative strategy changes
`human_override` to `true` and produces a materially different PageSpec: different hero headline,
different section order, different rendered LP.

**C — Unsupported claim.** A fabricated claim ID (`claim_fabricated_97_percent_in_7_days`) injected
into a `clinical_proof` section's `claim_refs` is deterministically rejected by `validate_spec()`
before the candidate can become eligible. Status: `BLOCKED`.

**D — Offer grounding.** A TBYB (Try Before You Buy) offer with its `source_of_truth` pointer
stripped is deterministically rejected. Every normally-generated PageSpec includes
`source_of_truth: "approved_commerce_source_required_for_production"` on TBYB offers; only a
tampered/synthetic case triggers the block, confirming the check is live rather than decorative.

**E — Runtime fallback.** Simulating a ranking/serving failure walks the pre-approved deterministic
chain (`last_known_good_ad_page → original_ad_destination → product_offer_market_baseline →
canonical_product_pdp`) and resolves without invoking any AI (`ai_invoked: false`).

**F — Cold start.** Forcing a decision context with zero exact/same-angle synthetic history rows
correctly sets `data_completeness: cold_start`, `human_review_required: true`, backs off to
same-product/global-prior evidence only, and recommends `safe_baseline + targeted_review +
controlled_test`.

**G — Bad input handling.**
- Non-video file → `415` clean validation error, no crash.
- 21MB file (over the 20MB inline limit) → `413` clear failure, no provider call attempted.
- Malformed/incomplete mocked provider JSON → Pydantic schema validation catches it before any
  PageSpec is built (`502`, no invalid PageSpec ever created).

**H — Arbitrary unseen video (the critical acceptance test).** This is the gap this pass closed.
See `TASK6_LIVE_RESULT.json` for the full record. Summary:

- Test input: `49be470d-9c4e-453b-b4f5-44075a63e1ec.mp4` — **not** one of the three bundled demo
  assets; its SHA-256 was confirmed absent from `data/video_profiles.json` before testing.
- Called the real running app: `POST /api/analyze` → `POST /api/strategy` → `POST /api/pagespec`,
  with no manual substitution of model output at any step.
- Result: HTTP 200, `analysis_mode: live_multimodal`, 11 real timestamped observations, correct
  product (GET-TAUT) and offer (Try Before You Buy, $5 shipping / 3-week trial — captured from
  actual on-screen text, not invented), `dominant_intent: launch_offer_demo`, strategy primary
  `offer_first` with `human_review_required: true`, PageSpec `validation_result: PASS`.
- The rendered hero image is an actual frame extracted from the uploaded video (not a bundled
  fixture image) — visually confirmed to match the model's own observation text.
- `run_regression.py`'s Test H additionally re-confirms this live path using a second,
  independently-generated unseen-SHA video (a metadata-remuxed copy of a bundled sample) so the
  suite is self-contained and doesn't depend on files outside this repo. This test is
  **credential-gated**: it runs for real if `GOOGLE_API_KEY`/`GEMINI_API_KEY` is set, and reports
  `SKIPPED_NO_CREDENTIAL` (not a failure) otherwise.

## Known limitations found during this pass

- **Frame extraction depends on ffmpeg.** The arbitrary-video path extracts hero/product/proof
  frames via ffmpeg. This environment had no system ffmpeg (no Homebrew), so
  `extract_generic_media()` now falls back to the portable `imageio-ffmpeg` binary
  (`requirements.txt`). If neither is available, frame extraction is skipped gracefully (`{}`) and
  the renderer falls back to no image, rather than the whole request failing.
- **Model self-reported category drift.** Left unconstrained, Gemini would return free-text
  sentences instead of the fixed `dominant_intent`/`proof.primary_type`/`offer.type` category
  tags the strategy engine keys on. Fixed by adding `Literal` enum constraints to the Pydantic
  schema used as `response_schema`, which Gemini's native structured output now respects.
- **Synthetic history label drift (pre-existing, not touched).** `data/synthetic_history.csv` uses
  `transformation`/`mechanism` as `ad_angle` values, while the strategy heuristic table and the
  three bundled fixtures use `transformation_story`/`benefit_demo`. This is not exercised by the
  three bundled demo videos, so it wasn't a blocking issue, but a live-analyzed video that Gemini
  classifies into either of those two values will not find same-angle evidence rows and will
  degrade to same-product/global priors (a cold-start-like path, not a crash). Documented here as
  a production-hardening item rather than fixed, per the "don't over-engineer" brief for this pass.

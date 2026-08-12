# MAËLYS Ad-to-Experience Prototype

A prototype for MAËLYS Part 2: given a video ad, automatically produce a landing page —
page copy, structure, and content recommendations — via an **ad-to-experience learning engine**,
not a single `video → LLM → HTML` call.

## What this demonstrates

1. **Video → Ad DNA.** A video ad is analyzed into timestamped observations and a structured
   Ad DNA (customer problem, hook, proof type, offer, objections, CTA intent). Works two ways:
   reproducible offline analysis for three bundled demo videos, and a real native-multimodal
   Gemini path for any other video you upload.
2. **Evidence-aware strategy.** A synthetic historical dataset (clearly labeled, not real MAËLYS
   data) is used to rank candidate landing-page archetypes (proof-first, offer-first, mechanism-
   first, story-first, benefit-first) by evidence tier — exact match, similar-angle, same-product
   prior, or global prior — combined with a hand-authored message-match heuristic.
3. **Selective human review.** When the top candidates are close (or evidence is cold-start),
   the system requires human review instead of auto-selecting. Choosing an alternative strategy
   regenerates the PageSpec live.
4. **Structured PageSpec, not free-form HTML.** The AI-adjacent layers only ever produce a typed
   PageSpec. A deterministic validator blocks unsupported claims and ungrounded offers before a
   candidate becomes eligible. Rendering is a deterministic mobile-first component system.
5. **Deterministic runtime fallback.** A simulated serving/ranking failure walks a pre-approved
   destination chain (last-known-good → original destination → product/offer baseline → PDP)
   without invoking any AI.

## Architecture

```
Video → Ad DNA (Gemini structured output, or offline fixture for the 3 demo videos)
      → candidate page strategies, ranked against synthetic evidence + semantic heuristic
      → decision gate: clear separation → auto-path · ambiguous/cold-start → human review
      → structured PageSpec (typed, not raw HTML)
      → deterministic claim/offer/component validator (BLOCK on violation)
      → deterministic mobile-first renderer → landing page
```
Offline/production framing: candidate generation and validation are meant to run offline per
ad × product × offer; a click-time server would only retrieve and lightly rank already-approved
PageSpecs — never generate a new page with an LLM at request time. This prototype runs the same
logic synchronously for demo purposes.

## Project structure

```
app.py                     FastAPI backend: Ad DNA, strategy, PageSpec, validation, endpoints
static/index.html          Single-file frontend (upload -> strategy -> review -> LP preview)
static/media/              Bundled hero/product/proof images for the 3 demo videos
data/video_profiles.json   Deterministic Ad DNA fixtures for the 3 bundled demo videos
data/product_kb.json       Grounded product claims, usage, and offer terms (source of truth)
data/synthetic_history.csv Reproducible synthetic evidence dataset (see disclosure below)
samples/                   The 3 bundled demo videos referenced by video_profiles.json
generate_synthetic_data.py Regenerates synthetic_history.csv from a fixed seed
run_regression.py          Full regression suite (see Tests below)
TEST_REPORT.md             Full test write-up and results
TASK6_LIVE_RESULT.json     Recorded live-provider acceptance-test result
```

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Run

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`.

## Using the 3 bundled videos

The UI's "Bundled test assets" list loads any of the three sample videos in `samples/` with one
click and runs the full pipeline. They have deterministic, content-derived Ad DNA profiles
(`data/video_profiles.json`) so the demo is reproducible offline, with no API key required:

- **GET-TAUT clinical/demo** — clear synthetic separation → auto-path → proof-first.
- **GET-TAUT launch/offer** — ambiguous → human review → offer-first vs benefit-first.
- **GET-DREAMY offer/social** — ambiguous → human review → proof-first vs offer-first.

The same product (GET-TAUT) producing two different preferred strategies from two different
creatives is the key proof that this isn't `product → fixed page`.

## Enabling live arbitrary-video inference

Set either env var (both are checked) before starting the app:

```bash
export GOOGLE_API_KEY="..."   # or GEMINI_API_KEY
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Upload any other video through the UI. It is analyzed with Gemini
(`gemini-3.6-flash` by default; override with `GEMINI_VIDEO_MODEL`) using native structured
output constrained to the same typed Ad DNA schema the bundled videos use, then re-validated with
Pydantic before it's allowed downstream. No credential → the app fails explicitly with a clear
error rather than returning a fake Ad DNA. Frame extraction for the rendered hero/proof images
uses a bundled portable ffmpeg binary (`imageio-ffmpeg`), so no system ffmpeg install is required.

## Synthetic-data disclosure

`data/synthetic_history.csv` is a reproducible synthetic dataset (fixed seed) built only to
exercise evidence retrieval, ranking, confidence, cold-start, and human-review mechanics. Every
percentage derived from it is labeled `(synthetic)` inline in the UI. **These numbers are not
MAËLYS performance data and must never be read as real CVR/ATC estimates.** Real-world performance
status is explicitly `unvalidated` throughout.

## Current prototype limitations

- Frame extraction for arbitrary uploads is best-effort (a few sampled frames, no shot detection/
  OCR/ASR); if extraction fails for any reason it degrades to no image rather than failing the
  request.
- `data/synthetic_history.csv`'s `ad_angle` values (`transformation`, `mechanism`) don't fully
  align with the strategy heuristic's category set (`transformation_story`, `benefit_demo`). Not
  exercised by the three bundled videos; a live-analyzed video classified into either value will
  fall back to same-product/global-prior evidence (cold-start-like behavior, not a crash).
- No production integrations (Meta/GA4/commerce/LTV) — intentionally out of scope for this
  take-home; see `TEST_REPORT.md` for the full list of what was and wasn't built.

## Tests

```bash
python run_regression.py
```

Runs the full regression suite in-process: all 3 bundled videos, human-review override, claim/offer
validation blocking, deterministic runtime fallback, cold start, bad/oversized/malformed input
handling, and (if `GOOGLE_API_KEY`/`GEMINI_API_KEY` is set) a live end-to-end pass against a
genuinely unseen video. See `TEST_REPORT.md` for the full write-up and `TASK6_LIVE_RESULT.json`
for the recorded live-provider acceptance-test result.

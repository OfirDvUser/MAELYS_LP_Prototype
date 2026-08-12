# MAËLYS Ad-to-Landing-Page Prototype

Prototype for Part 2 of the MAËLYS Head of AI assignment: given a video ad, automatically
generate a matching landing page — page strategy, copy, structure, and content
recommendations — with ATC/CVR as the target business outcome.

## Main Functionality

- Analyzes a video ad into structured **Ad DNA** (customer problem, hook, proof type, offer, CTA intent).
- Selects a page **strategy** using product/claims/offer knowledge and historical evidence.
- Generates a structured **PageSpec** — never free-form HTML — and validates claims, offers, and components before rendering.
- Renders a mobile-first landing-page preview.
- Requires human review only when the decision is ambiguous or evidence is cold-start; otherwise auto-selects.
- Falls back deterministically (no AI) if a serving decision fails.
- Works with 3 bundled demo videos out of the box, or any new video via live Gemini multimodal analysis.

The bundled historical performance dataset is **synthetic** — used only to demonstrate ranking,
confidence, and review mechanics, not MAËLYS performance.

## Architecture

```
Video → Ad DNA → strategy (evidence + heuristic) → human review (if needed)
      → PageSpec → validation (blocks unsupported claims/offers) → landing page
```

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. The three bundled videos load directly from the UI.

For live analysis of a new video, set a Gemini API key first:

```bash
export GOOGLE_API_KEY="YOUR_KEY"   # or GEMINI_API_KEY
```

## Tests

```bash
python run_regression.py
```

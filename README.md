# MAËLYS Ad-to-Landing-Page Prototype

## Context

Prototype for Part 2 of the MAËLYS Head of AI assignment.

The system takes a **video advertisement** as input and generates a matching landing-page experience, including **page strategy, copy, structure, and content recommendations**, with ATC/CVR as the main business objective.

## Main Functionality

* Analyzes the video into structured **Ad DNA**.
* Uses product, claims, offer, and available historical evidence to select an appropriate **page strategy**.
* Generates a structured **PageSpec** rather than free-form HTML.
* Validates claims, offers, and supported components before rendering.
* Produces a mobile-first landing-page preview.
* Supports confidence-aware behavior, including human review for ambiguous or cold-start cases.
* Includes deterministic fallback behavior if a serving decision fails.
* Supports both:

  * three reproducible bundled demo videos,
  * live multimodal analysis for new videos when a Gemini API key is configured.

The included historical performance dataset is **synthetic** and is used only to demonstrate ranking, confidence, cold-start, and review mechanics. It does not represent MAËLYS performance.

## Run

Create the environment and install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Start the application:

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open:

```text
http://127.0.0.1:8000
```

The three bundled demo videos can be loaded directly from the UI.

For live analysis of a new video, set a Gemini API key before starting the app:

```bash
export GOOGLE_API_KEY="YOUR_KEY"
# or GEMINI_API_KEY

python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

To run the regression suite:

```bash
python run_regression.py
```

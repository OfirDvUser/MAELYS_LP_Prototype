from __future__ import annotations

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from pathlib import Path
from typing import Literal
import asyncio
import hashlib
import json
import math
import os
import subprocess
import tempfile

import pandas as pd

ROOT = Path(__file__).parent
DATA = ROOT / 'data'
SAMPLES = ROOT / 'samples'
STATIC = ROOT / 'static'
profiles = json.loads((DATA / 'video_profiles.json').read_text())
product_kb = json.loads((DATA / 'product_kb.json').read_text())
history = pd.read_csv(DATA / 'synthetic_history.csv')

app = FastAPI(title='MAELYS Ad-to-Experience Prototype')
app.mount('/static', StaticFiles(directory=str(STATIC)), name='static')
app.mount('/samples', StaticFiles(directory=str(SAMPLES)), name='samples')

PAGE_LABELS = {
    'offer_first': 'Offer / risk-reversal first',
    'proof_first': 'Clinical / proof first',
    'mechanism_first': 'Mechanism / product-demo first',
    'story_first': 'Story / transformation first',
    'benefit_first': 'Benefit-first baseline',
}

RUNTIME_FALLBACK_ORDER = [
    'last_known_good_ad_page',
    'original_ad_destination',
    'product_offer_market_baseline',
    'canonical_product_pdp',
]

LIVE_VIDEO_MODEL_DEFAULT = 'gemini-3.6-flash'
# Conservative inline limit for the take-home demo. Paid-social clips here are ~3 MB.
# Larger/longer media should use Gemini Files API in a production implementation.
LIVE_VIDEO_INLINE_MAX_BYTES = 20 * 1024 * 1024
# Bounds a provider hang to an explicit error rather than a request that never returns.
LIVE_VIDEO_TIMEOUT_MS = 90 * 1000
SUPPORTED_VIDEO_MIME_TYPES = {
    'video/mp4', 'video/mpeg', 'video/mov', 'video/avi', 'video/x-flv',
    'video/mpg', 'video/webm', 'video/wmv', 'video/3gpp',
}


MEDIA_BY_HASH = {
    '2ceb6022ea5dba3ad503a010eaebb0f046239aaf8991ad266072fcb802a17189': {
        'hero': '/static/media/dreamy_hero.jpg',
        'product': '/static/media/dreamy_product.jpg',
        'proof': '/static/media/dreamy_proof.jpg',
        'mechanism': '/static/media/dreamy_product.jpg',
    },
    'f744619ec097d749192e4506bfcace6bed8d015495bda061f5c35cd9c5637f75': {
        'hero': '/static/media/taut_clinical_hero.jpg',
        'product': '/static/media/taut_clinical_product.jpg',
        'proof': '/static/media/taut_clinical_proof.jpg',
        'mechanism': '/static/media/taut_clinical_mechanism.jpg',
    },
    '0d6fd65add2f5b7d15f04a00d21904307255ba4893aef2ea529fd5f1d25d137a': {
        'hero': '/static/media/taut_launch_hero.jpg',
        'product': '/static/media/taut_launch_texture.jpg',
        'proof': '/static/media/taut_launch_proof.jpg',
        'mechanism': '/static/media/taut_launch_texture.jpg',
    },
}

class StrategyRequest(BaseModel):
    analysis: dict
    customer_context: str = 'new'
    device: str = 'mobile'

class PageSpecRequest(BaseModel):
    analysis: dict
    strategy: dict
    reviewer_choice: str | None = None

class RuntimeFallbackRequest(BaseModel):
    unavailable: list[str] = Field(default_factory=list)
    reason: str = 'ranking_or_serving_failure'


class LiveObservation(BaseModel):
    time: str
    visual: str
    onscreen_text: str | None = None


class LiveProof(BaseModel):
    primary_type: Literal['clinical', 'social_proof', 'product_demo', 'before_after', 'testimonial', 'other']
    secondary_types: list[str] = Field(default_factory=list)
    claims_mentioned: list[str] = Field(default_factory=list)


class LiveOffer(BaseModel):
    type: Literal['try_before_you_buy', 'direct_purchase', 'unknown']
    message: str
    terms_extracted: list[str] = Field(default_factory=list)


class LiveCreatorVisual(BaseModel):
    format: str
    creator_present: bool
    product_demo_present: bool
    before_after_present: bool


class LiveAdDNA(BaseModel):
    customer_problem: str
    audience_context: list[str] = Field(default_factory=list)
    dominant_intent: Literal['offer_social_proof', 'clinical_demo', 'launch_offer_demo', 'transformation_story', 'benefit_demo', 'other']
    primary_angle: str
    hook: str
    primary_promise: str
    emotional_frame: str
    proof: LiveProof
    offer: LiveOffer
    creator_visual: LiveCreatorVisual
    objections_raised: list[str] = Field(default_factory=list)
    cta_intent: str


class LiveVideoAnalysis(BaseModel):
    asset_name: str
    product: Literal['GET-DREAMY', 'GET-TAUT', 'UNKNOWN']
    duration_sec: float | None = None
    observations: list[LiveObservation]
    ad_dna: LiveAdDNA


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_ffmpeg_exe() -> str | None:
    """Prefer a system ffmpeg; fall back to the portable binary from imageio-ffmpeg.

    Kept a soft dependency: if neither is available, frame extraction is skipped and the
    renderer falls back to no image rather than the request failing outright.
    """
    import shutil
    system_ffmpeg = shutil.which('ffmpeg')
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def extract_generic_media(data: bytes, file_hash_value: str, duration_hint: float | None = None) -> dict:
    """Extract three representative frames for arbitrary uploads.

    This is intentionally lightweight: the multimodal model decides semantics, while these
    frames only give the deterministic renderer visually continuous source material. Frame
    extraction is best-effort — if no ffmpeg binary is available, this returns {} and the
    renderer falls back to no asset rather than failing the whole analysis request.
    """
    out_dir = STATIC / 'media' / 'generated'
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = file_hash_value[:12]
    targets = {
        'hero': out_dir / f'{prefix}_hero.jpg',
        'product': out_dir / f'{prefix}_product.jpg',
        'proof': out_dir / f'{prefix}_proof.jpg',
        'mechanism': out_dir / f'{prefix}_product.jpg',
    }
    if targets['hero'].exists() and targets['product'].exists() and targets['proof'].exists():
        return {k: '/static/' + str(v.relative_to(STATIC)).replace('\\','/') for k, v in targets.items()}

    ffmpeg_exe = _resolve_ffmpeg_exe()
    if not ffmpeg_exe:
        return {}

    with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    try:
        duration = duration_hint if duration_hint and duration_hint > 0 else 30.0
        times = {'hero': max(.5, duration*.10), 'product': max(1.0, duration*.45), 'proof': max(1.5, duration*.75)}
        for role, sec in times.items():
            try:
                subprocess.run([
                    ffmpeg_exe,'-loglevel','error','-y','-ss',f'{sec:.2f}','-i',str(tmp_path),'-frames:v','1','-q:v','3',str(targets[role])
                ], timeout=20, check=False)
            except Exception:
                pass
        return {k: '/static/' + str(v.relative_to(STATIC)).replace('\\','/') for k, v in targets.items() if v.exists()}
    finally:
        try: tmp_path.unlink()
        except Exception: pass

def live_multimodal_analysis(data: bytes, filename: str, mime_type: str) -> dict:
    """Analyze an arbitrary short video with Gemini when a credential is configured.

    The three bundled assets remain reproducible offline. This path is intentionally narrow:
    it proves real native multimodal reasoning into the same Ad DNA contract without making
    an external provider a hard dependency of the take-home demo.
    """
    api_key = os.getenv('GOOGLE_API_KEY') or os.getenv('GEMINI_API_KEY')
    if not api_key:
        raise HTTPException(
            422,
            detail=(
                'Unknown video. The bundled assets work offline. To analyze an arbitrary video, '
                'set GOOGLE_API_KEY or GEMINI_API_KEY and restart the app; the same Ad DNA contract '
                'will use live multimodal inference.'
            ),
        )

    resolved_mime = (mime_type or 'video/mp4').lower().split(';', 1)[0].strip()
    if resolved_mime not in SUPPORTED_VIDEO_MIME_TYPES:
        raise HTTPException(415, detail=f'Unsupported live-video MIME type: {resolved_mime}')
    if len(data) > LIVE_VIDEO_INLINE_MAX_BYTES:
        raise HTTPException(
            413,
            detail=(
                f'Prototype live-video path accepts inline clips up to {LIVE_VIDEO_INLINE_MAX_BYTES // (1024*1024)} MB. '
                'Use the Files API for larger/longer videos in production.'
            ),
        )

    try:
        from google import genai
        from google.genai import types as genai_types
    except Exception as exc:
        raise HTTPException(
            500,
            detail='A Gemini credential is set but google-genai is not installed. Run pip install -r requirements.txt.',
        ) from exc

    client = genai.Client(api_key=api_key)
    model = os.getenv('GEMINI_VIDEO_MODEL', LIVE_VIDEO_MODEL_DEFAULT)
    prompt = """
Analyze this paid-social body-care video for a landing-page decision system.
Rules:
- Separate observation from inference. Observations must describe only what is visible/audible.
- Use MM:SS timestamps for salient changes or claims.
- Do not invent clinical claims, prices, trial terms, or customer attributes.
- If text/audio is uncertain, omit it rather than guessing.
- Classify dominant_intent, proof.primary_type, and offer.type using ONLY the enum values allowed by the schema.
- Keep Ad DNA compact and relevant to landing-page strategy.
""".strip()

    # Native structured output: the provider response is constrained to LiveVideoAnalysis's
    # JSON schema, then re-validated with Pydantic below. No regex/manual JSON extraction.
    # A bounded timeout turns a provider hang into an explicit error instead of a request that
    # never returns (this call also runs off the event loop thread — see the /api/analyze route).
    try:
        response = client.models.generate_content(
            model=model,
            contents=[
                genai_types.Part.from_bytes(data=data, mime_type=resolved_mime),
                prompt,
            ],
            config=genai_types.GenerateContentConfig(
                response_mime_type='application/json',
                response_schema=LiveVideoAnalysis,
                http_options=genai_types.HttpOptions(timeout=LIVE_VIDEO_TIMEOUT_MS),
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            504 if 'timeout' in type(exc).__name__.lower() else 502,
            detail=f'Live multimodal analysis failed: {type(exc).__name__}: {exc}',
        ) from exc

    try:
        result = LiveVideoAnalysis.model_validate_json(response.text).model_dump()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            502,
            detail=f'Live multimodal provider response failed schema validation: {exc}',
        ) from exc

    if not result['observations']:
        raise HTTPException(422, detail='Live video analysis returned no auditable observations.')

    product = result.get('product', 'UNKNOWN')
    if product not in product_kb:
        raise HTTPException(
            422,
            detail=f'Video analysis returned unsupported product: {product}. Demo KB currently covers GET-DREAMY and GET-TAUT.',
        )

    result['analysis_provenance'] = (
        f'Live native multimodal video inference with {model}; timestamped observations are '
        'validated and normalized into the same Ad DNA contract as the bundled assets.'
    )
    result['analysis_mode'] = 'live_multimodal'
    result['live_model'] = model
    result['filename'] = filename
    result['sha256'] = file_hash(data)
    result['media'] = extract_generic_media(data, result['sha256'], result.get('duration_sec'))
    return result


def resolve_runtime_fallback(unavailable: list[str] | None = None, reason: str = 'ranking_or_serving_failure') -> dict:
    """Resolve a technical serving failure without invoking AI.

    `unavailable` represents destinations that cannot currently be served. The resolver walks
    a pre-approved deterministic chain and returns the first eligible destination.
    """
    unavailable_set = set(unavailable or [])
    attempted = []
    selected = None
    for destination in RUNTIME_FALLBACK_ORDER:
        attempted.append(destination)
        if destination not in unavailable_set:
            selected = destination
            break
    return {
        'reason': reason,
        'selected_destination': selected,
        'attempted': attempted,
        'unavailable': sorted(unavailable_set),
        'ai_invoked': False,
        'status': 'RESOLVED' if selected else 'NO_ELIGIBLE_DESTINATION',
    }

def evidence_for(product: str, angle: str, page: str, context: str, device: str):
    scopes = [
        ('exact', (history['product'] == product) & (history['ad_angle'] == angle) & (history['page_archetype'] == page) & (history['customer_context'] == context) & (history['device'] == device), 1.0),
        ('same_angle_cross_product', (history['ad_angle'] == angle) & (history['page_archetype'] == page) & (history['customer_context'] == context) & (history['device'] == device), .65),
        ('same_product', (history['product'] == product) & (history['page_archetype'] == page) & (history['customer_context'] == context) & (history['device'] == device), .35),
        ('global_page_prior', (history['page_archetype'] == page) & (history['customer_context'] == context) & (history['device'] == device), .15),
    ]
    parts = []
    for name, mask, prior_weight in scopes:
        d = history[mask]
        if len(d) == 0:
            continue
        sess = int(d.sessions.sum())
        pur = int(d.purchases.sum())
        atc = int(d.atcs.sum())
        cvr = pur / sess if sess else 0
        atcr = atc / sess if sess else 0
        parts.append({
            'scope': name,
            'weight': prior_weight,
            'sessions': sess,
            'purchases': pur,
            'atcs': atc,
            'cvr': cvr,
            'atc_rate': atcr,
            'aov': float((d.aov * d.purchases.clip(lower=1)).sum() / d.purchases.clip(lower=1).sum()),
            'ltv90': float((d.ltv90 * d.purchases.clip(lower=1)).sum() / d.purchases.clip(lower=1).sum()),
        })
    pred = None
    totalw = 0
    for p in reversed(parts):
        reliability = min(1.0, math.sqrt(p['sessions']) / 35) * p['weight']
        if pred is None:
            pred = p['cvr']
            totalw = reliability
        else:
            pred = (pred * totalw + p['cvr'] * reliability) / (totalw + reliability)
            totalw += reliability
    exact = next((p for p in parts if p['scope'] == 'exact'), None)
    return pred or 0, parts, exact


def semantic_match_heuristic(angle: str, page: str) -> float:
    tables = {
        'offer_social_proof': {'offer_first': 1, 'proof_first': .8, 'story_first': .45, 'benefit_first': .4, 'mechanism_first': .2},
        'clinical_demo': {'proof_first': 1, 'mechanism_first': .9, 'benefit_first': .45, 'offer_first': .35, 'story_first': .2},
        'launch_offer_demo': {'offer_first': 1, 'benefit_first': .85, 'mechanism_first': .7, 'proof_first': .5, 'story_first': .25},
        'transformation_story': {'story_first': 1, 'proof_first': .85, 'benefit_first': .55, 'offer_first': .35, 'mechanism_first': .3},
        'benefit_demo': {'benefit_first': 1, 'mechanism_first': .75, 'proof_first': .65, 'offer_first': .45, 'story_first': .3},
    }
    return tables.get(angle, {}).get(page, .5)


def build_strategy(analysis: dict, context='new', device='mobile'):
    dna = analysis['ad_dna']
    product = analysis['product']
    angle = dna['dominant_intent']
    candidates = []
    for page in PAGE_LABELS:
        pred, parts, exact = evidence_for(product, angle, page, context, device)
        semantic = semantic_match_heuristic(angle, page)
        score = pred + semantic * 0.002
        exact_sessions = exact['sessions'] if exact else 0
        candidates.append({
            'page_archetype': page,
            'label': PAGE_LABELS[page],
            'predicted_cvr': round(pred, 4),
            'predicted_atc': round(parts[0]['atc_rate'] if parts else 0, 4),
            'score': round(score, 5),
            'exact_sessions': exact_sessions,
            'evidence': parts,
            'semantic_match': semantic,
            'semantic_match_method': 'hand_authored_heuristic',
        })
    candidates.sort(key=lambda x: x['score'], reverse=True)
    top, second = candidates[0], candidates[1]
    margin = top['predicted_cvr'] - second['predicted_cvr']
    cold_start = max((c['exact_sessions'] for c in candidates), default=0) == 0
    data_completeness = 'cold_start' if cold_start else 'matched_history'
    if top['exact_sessions'] >= 7000 and margin >= 0.006:
        separation = 'high'
    elif top['exact_sessions'] >= 3000 and margin >= 0.0035:
        separation = 'medium'
    else:
        separation = 'low'

    risk = []
    if dna.get('offer', {}).get('type') == 'try_before_you_buy':
        risk.append('offer_terms')
    if dna.get('proof', {}).get('primary_type') == 'clinical' or dna.get('proof', {}).get('claims_mentioned'):
        risk.append('claims')
    ambiguous = margin < 0.005
    human_review = cold_start or separation == 'low' or (separation == 'medium' and (ambiguous or len(risk) > 0))
    if cold_start:
        review_reason = 'Cold start: no exact matched history exists for this ad-intent/context. Use broader priors, keep the safe baseline eligible, and review/test before aggressive personalization.'
        rationale = (
            f"Cold-start case: no exact synthetic history exists for intent '{angle.replace('_', ' ')}'. "
            f"{top['label']} ranks above {second['label']} using broader same-product/global evidence plus the hand-authored message-match heuristic."
        )
    else:
        review_reason = 'Top strategies are close and/or offer/claim risk warrants targeted review.' if human_review else 'Synthetic separation is sufficient to demonstrate the prototype auto-path.'
        rationale = (
            f"Within the synthetic test harness, {top['label']} ranks above {second['label']} "
            f"({top['predicted_cvr'] * 100:.1f}% vs {second['predicted_cvr'] * 100:.1f}% illustrative CVR). "
            f"The ad's dominant intent is '{angle.replace('_', ' ')}'."
        )
    return {
        'data_mode': 'SYNTHETIC_PROTOTYPE_ONLY',
        'grounding_status': product_kb[product]['grounding_status'],
        'performance_evidence': 'synthetic_only',
        'synthetic_decision_separation': separation,
        'real_world_performance_confidence': 'unvalidated',
        'data_completeness': data_completeness,
        'cold_start': cold_start,
        'human_review_required': human_review,
        'review_reason': review_reason,
        'recommended_learning_action': 'safe_baseline + targeted_review + controlled_test' if cold_start else ('targeted_review' if human_review else 'auto_select_with_override'),
        'risk_flags': risk,
        'margin_cvr': round(margin, 4),
        'primary': top,
        'alternative': second,
        'candidates': candidates,
        'rationale': rationale,
        'disclaimer': 'Synthetic outcomes validate decision mechanics only. Absolute CVR and uplift are illustrative, not MAELYS performance estimates.',
    }


def copy_for(product: str, dna: dict, strategy: str):
    problem = dna.get('customer_problem', 'body-care goals')
    promise = dna.get('primary_promise', 'A more relevant body-care experience')
    if product == 'GET-DREAMY':
        product_descriptor = 'Body Toning Whip'
    else:
        product_descriptor = 'Body Firming Mousse'

    if strategy == 'offer_first':
        hero = f"Try {product} before you buy it."
        sub = f"No commitment, no risk — try the {product_descriptor.lower()} at home and see if it works for {problem.lower()}."
        eyebrow = 'TRY BEFORE YOU BUY'
        order = ['offer', 'social_proof', 'product_solution', 'clinical_proof', 'faq']
    elif strategy == 'proof_first':
        hero = f"{promise}."
        sub = f"See the proof behind {product}, then decide for yourself."
        eyebrow = 'PROVEN RESULTS'
        order = ['clinical_proof', 'product_solution', 'social_proof', 'offer', 'faq']
    elif strategy == 'mechanism_first':
        hero = f"Meet {product}."
        sub = f"A {product_descriptor.lower()} designed to fit right into the routine you already have."
        eyebrow = 'HOW IT WORKS'
        order = ['mechanism', 'product_solution', 'clinical_proof', 'offer', 'faq']
    elif strategy == 'story_first':
        hero = dna.get('hook') or promise
        sub = f"Real results for {problem.lower()} — see what's possible with {product}."
        eyebrow = 'REAL RESULTS'
        order = ['problem_story', 'transformation_proof', 'product_solution', 'clinical_proof', 'offer', 'faq']
    else:
        hero = f"Why people choose {product}."
        sub = "Everything you need to know — results, routine, and a risk-free trial."
        eyebrow = 'WHY PEOPLE LOVE IT'
        order = ['benefit_strip', 'product_solution', 'clinical_proof', 'offer', 'faq']
    return hero, sub, eyebrow, order


def asset_for(analysis: dict, role: str) -> str | None:
    media = analysis.get('media') or MEDIA_BY_HASH.get(analysis.get('sha256'), {})
    return media.get(role) or media.get('hero')


def section_copy(product: str, dna: dict, kb: dict, section_type: str) -> dict:
    problem = dna.get('customer_problem') or 'your body-care goals'
    promise = dna.get('primary_promise') or f"a visible difference with {product}"
    hook = dna.get('hook')

    if section_type == 'problem_story':
        return {
            'eyebrow': 'SOUND FAMILIAR?',
            'headline': hook or f"Still dealing with {problem.lower()}?",
            'body': f"{product} was made for exactly this. Here's how it can help.",
        }
    if section_type == 'product_solution':
        return {
            'eyebrow': product,
            'headline': promise,
            'body': kb.get('usage', 'Follow current approved product instructions.'),
        }
    if section_type == 'mechanism':
        return {
            'eyebrow': 'HOW IT FEELS',
            'headline': 'A texture made for your routine.',
            'body': f"{product} is designed to absorb quickly and fit easily into the routine you already have.",
        }
    if section_type == 'social_proof':
        return {
            'eyebrow': 'CUSTOMER PROOF',
            'headline': 'Real people, real results.',
            'body': f"See why customers keep coming back to {product}.",
        }
    if section_type == 'transformation_proof':
        return {
            'eyebrow': 'SEE THE DIFFERENCE',
            'headline': 'See the transformation for yourself.',
            'body': f"Real before-and-after results from {product} customers.",
        }
    if section_type == 'benefit_strip':
        benefits = [c['text'] for c in kb.get('public_claims', [])[:3]]
        return {'eyebrow': 'AT A GLANCE', 'headline': "What you'll notice.", 'benefits': benefits}
    if section_type == 'clinical_proof':
        return {'eyebrow': 'PROVEN RESULTS', 'headline': 'Backed by real results.', 'claims': kb.get('public_claims', [])}
    if section_type == 'offer':
        days = kb.get('offer', {}).get('trial_days')
        return {
            'eyebrow': 'TRY BEFORE YOU BUY',
            'headline': f"Try it at home{f' for {days} days' if days else ''}.",
            'body': 'Love it or return it — no risk, no pressure.',
        }
    if section_type == 'faq':
        days = kb.get('offer', {}).get('trial_days')
        trial_line = f"try it at home{f' for {days} days' if days else ''}"
        return {
            'eyebrow': 'FAQ',
            'headline': 'Questions? We have answers.',
            'items': [
                {'q': 'How do I use it?', 'a': kb.get('usage', 'Follow current approved product instructions.')},
                {'q': 'What can I expect?', 'a': 'Visible results with consistent use — see our proven claims above.'},
                {'q': 'How does Try Before You Buy work?', 'a': f"Get {product}, {trial_line}, and only pay if you decide to keep it."},
            ],
        }
    return {'eyebrow': product, 'headline': section_type.replace('_', ' ').title(), 'body': ''}


def validate_spec(spec: dict, kb: dict) -> dict:
    errors = []
    warnings = []
    allowed = set(kb.get('approved_components', [])) | {'social_proof', 'benefit_strip', 'problem_story', 'product_solution'}
    claim_ids = {c['id'] for c in kb.get('public_claims', [])}
    for section in spec['sections']:
        if section['type'] not in allowed:
            errors.append(f"Unknown/unapproved component: {section['type']}")
        for claim_id in section.get('claim_refs', []):
            if claim_id not in claim_ids:
                errors.append(f'Unknown claim reference: {claim_id}')
        if section.get('asset_ref') and not str(section['asset_ref']).startswith('/static/media/'):
            warnings.append(f"Asset {section['asset_ref']} is not from the bundled approved-demo media set.")
    if spec.get('offer', {}).get('type') == 'try_before_you_buy' and not spec.get('offer', {}).get('source_of_truth'):
        errors.append('TBYB offer has no source-of-truth pointer.')
    if not spec.get('hero', {}).get('headline'):
        errors.append('Hero headline missing.')
    return {
        'status': 'PASS' if not errors else 'BLOCKED',
        'errors': errors,
        'warnings': warnings,
        'fallback_if_blocked': 'last_known_good_ad_page → original_ad_destination → product_offer_market_baseline → canonical_product_pdp',
    }


def page_spec(analysis: dict, strategy_result: dict, selected: str):
    dna = analysis['ad_dna']
    product = analysis['product']
    kb = product_kb[product]
    hero, sub, eyebrow, order = copy_for(product, dna, selected)

    media = analysis.get('media') or MEDIA_BY_HASH.get(analysis.get('sha256'), {})
    sections = []
    for i, t in enumerate(order, 1):
        obj = {'type': t, 'priority': i, 'content': section_copy(product, dna, kb, t)}
        if t == 'clinical_proof':
            obj['claim_refs'] = [c['id'] for c in kb['public_claims']]
        if t == 'offer':
            obj['offer_ref'] = 'current_tbyb_terms'
            obj['copy_rule'] = 'Resolve live terms; do not infer price/shipping from creative.'
        if t in ('transformation_proof', 'social_proof'):
            obj['asset_rule'] = 'approved_assets_only'
            obj['asset_ref'] = asset_for(analysis, 'proof')
        elif t == 'mechanism':
            obj['asset_ref'] = asset_for(analysis, 'mechanism')
        elif t == 'product_solution':
            obj['asset_ref'] = asset_for(analysis, 'product')

        sections.append(obj)

    cta = 'Try Before You Buy' if dna.get('offer', {}).get('type') == 'try_before_you_buy' else 'Shop Now'
    spec = {
        'page_spec_id': f"{product.lower()}_{selected}_demo_v3",
        'source_asset': analysis['asset_name'],
        'product': product,
        'selected_strategy': selected,
        'strategy_label': PAGE_LABELS[selected],
        'human_override': selected != strategy_result['primary']['page_archetype'],
        'hero': {
            'eyebrow': eyebrow,
            'headline': hero,
            'subheadline': sub,
            'cta': cta,
            'asset_ref': asset_for(analysis, 'hero'),
        },
        'offer': {
            'type': kb.get('offer', {}).get('type', 'unknown'),
            'trial_days': kb.get('offer', {}).get('trial_days'),
            'source_of_truth': 'approved_commerce_source_required_for_production',
        },
        'sections': sections,
        'recommendations': [
            f"Preserve the ad's {dna['dominant_intent'].replace('_', ' ')} intent in the first screen.",
            f"Use {dna['proof']['primary_type'].replace('_', ' ')} as a primary content cue while grounding claims to the product KB.",
            'Reuse a relevant frame/asset from the ad family to strengthen visual message continuity.',
            'Keep offer/trial terms consistent with the current commerce source; never trust creative text as the source of truth.',
            'Use approved transformation/UGC assets only; do not synthesize before/after proof.',
        ],
        'decision_support': {
            'grounding_status': strategy_result['grounding_status'],
            'performance_evidence': 'synthetic_only',
            'synthetic_decision_separation': strategy_result['synthetic_decision_separation'],
            'real_world_performance_confidence': 'unvalidated',
            'data_completeness': strategy_result.get('data_completeness', 'matched_history'),
            'cold_start': strategy_result.get('cold_start', False),
            'human_review_required': strategy_result['human_review_required'],
            'recommended_learning_action': strategy_result.get('recommended_learning_action'),
        },
        'runtime_fallback': {
            'low_confidence': 'safe_ad_or_product_baseline + controlled learning',
            'technical_failure': RUNTIME_FALLBACK_ORDER,
            'resolver': 'deterministic_no_ai',
        },
    }
    spec['validation_result'] = validate_spec(spec, kb)
    return spec


@app.get('/', response_class=HTMLResponse)
def home():
    return (STATIC / 'index.html').read_text()


@app.get('/api/samples')
def samples():
    out = []
    sample_hashes = {hashlib.sha256(f.read_bytes()).hexdigest(): f.name for f in SAMPLES.glob('*.mp4')}
    for h, p in profiles.items():
        out.append({'hash': h, 'filename': sample_hashes.get(h), 'asset_name': p['asset_name'], 'product': p['product']})
    return out


@app.post('/api/analyze')
async def analyze(video: UploadFile = File(...)):
    data = await video.read()
    h = file_hash(data)
    if h in profiles:
        p = json.loads(json.dumps(profiles[h]))
        p['sha256'] = h
        p['filename'] = video.filename
        p['analysis_mode'] = 'content_derived_test_asset_profile'
        p['media'] = MEDIA_BY_HASH.get(h, {})
        return p
    # live_multimodal_analysis is a blocking call (provider request + ffmpeg subprocess calls);
    # run it off the event loop thread so a slow/hanging analysis doesn't freeze the whole server.
    return await asyncio.to_thread(
        live_multimodal_analysis, data, video.filename or 'uploaded.mp4', video.content_type or 'video/mp4'
    )


@app.post('/api/strategy')
def strategy(req: StrategyRequest):
    return build_strategy(req.analysis, req.customer_context, req.device)


@app.post('/api/pagespec')
def pagespec(req: PageSpecRequest):
    selected = req.reviewer_choice or req.strategy['primary']['page_archetype']
    if selected not in PAGE_LABELS:
        raise HTTPException(400, 'Unknown strategy')
    return page_spec(req.analysis, req.strategy, selected)


@app.post('/api/runtime-fallback')
def runtime_fallback(req: RuntimeFallbackRequest):
    return resolve_runtime_fallback(req.unavailable, req.reason)


@app.get('/api/synthetic-summary')
def synthetic_summary():
    return {
        'rows': len(history),
        'seed': int(history.seed.iloc[0]),
        'source': 'SYNTHETIC_PROTOTYPE_ONLY',
        'fields': list(history.columns),
        'assumptions': 'Modest ad-angle × page-archetype interaction effects + context/device adjustments + random noise. Designed to create both clear and ambiguous decisions.',
    }


@app.get('/api/capabilities')
def capabilities():
    credential_configured = bool(os.getenv('GOOGLE_API_KEY') or os.getenv('GEMINI_API_KEY'))
    return {
        'bundled_asset_analysis': True,
        'generic_live_video_analysis': credential_configured,
        'live_multimodal_path_implemented': True,
        'live_multimodal_credential_configured': credential_configured,
        'generic_live_video_model': os.getenv('GEMINI_VIDEO_MODEL', LIVE_VIDEO_MODEL_DEFAULT),
        'live_inline_limit_mb': LIVE_VIDEO_INLINE_MAX_BYTES // (1024 * 1024),
        'synthetic_evidence': True,
        'interactive_human_review': True,
        'dynamic_pagespec': True,
        'deterministic_validation': True,
        'runtime_fallback_policy': True,
    }

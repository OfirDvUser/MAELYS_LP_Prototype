"""Consolidated regression suite for the MAELYS Ad-to-Experience prototype.

Exercises the app in-process (FastAPI TestClient) end to end:
  A. Three bundled videos -> Ad DNA -> strategy -> PageSpec (clear + ambiguous decisions)
  B. Human review override changes PageSpec / hero / section order
  C. Deterministic validator BLOCKs a fabricated/unsupported claim reference
  D. Deterministic validator BLOCKs a TBYB offer with no source-of-truth pointer
  E. Deterministic runtime fallback resolves without invoking any AI
  F. Cold-start decision: no exact/same-angle history -> broader priors + human review
  G. Bad file / oversized file / malformed provider response are handled cleanly
  H. (optional, credential-gated) Arbitrary unseen video via the real Gemini live path

Tests A-G require no network access or API credential and always run. Test H only runs
if GOOGLE_API_KEY or GEMINI_API_KEY is set in the environment; otherwise it is reported
as SKIPPED_NO_CREDENTIAL rather than failing the suite.

Usage: python3 run_regression.py
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app as demo

ROOT = Path(__file__).parent
client = TestClient(demo.app)
results = {}


def section(name):
    print(f"\n=== {name} ===")


def analyze_sample(filename: str) -> dict:
    payload = (ROOT / 'samples' / filename).read_bytes()
    r = client.post('/api/analyze', files={'video': (filename, payload, 'video/mp4')})
    assert r.status_code == 200, r.text
    return r.json()


def strategy_for(analysis: dict, context='new', device='mobile') -> dict:
    r = client.post('/api/strategy', json={'analysis': analysis, 'customer_context': context, 'device': device})
    assert r.status_code == 200, r.text
    return r.json()


def pagespec_for(analysis: dict, strategy: dict, choice: str) -> dict:
    r = client.post('/api/pagespec', json={'analysis': analysis, 'strategy': strategy, 'reviewer_choice': choice})
    assert r.status_code == 200, r.text
    return r.json()


# --- A + B: three bundled videos, clear vs ambiguous decisions, human override --------------
section('A+B: bundled videos regression + human override')
EXPECTED = {
    'eaab0240-1dbe-4334-a2b9-41932584660e.mp4': {'intent': 'offer_social_proof', 'review': True, 'primary': 'proof_first', 'alternative': 'offer_first'},
    '15b9d12a-6e52-4f45-bf11-787284ba8604.mp4': {'intent': 'clinical_demo', 'review': False, 'primary': 'proof_first', 'alternative': 'mechanism_first'},
    '04030c64-efa0-44c2-a2a1-b68c29f1c5a4.mp4': {'intent': 'launch_offer_demo', 'review': True, 'primary': 'offer_first', 'alternative': 'benefit_first'},
}
bundled_results = []
for sample in client.get('/api/samples').json():
    filename = sample['filename']
    exp = EXPECTED[filename]
    analysis = analyze_sample(filename)
    strategy = strategy_for(analysis)

    assert analysis['ad_dna']['dominant_intent'] == exp['intent']
    assert strategy['human_review_required'] == exp['review']
    assert strategy['primary']['page_archetype'] == exp['primary']
    assert strategy['alternative']['page_archetype'] == exp['alternative']

    primary_spec = pagespec_for(analysis, strategy, strategy['primary']['page_archetype'])
    alternative_spec = pagespec_for(analysis, strategy, strategy['alternative']['page_archetype'])

    assert primary_spec['validation_result']['status'] == 'PASS'
    assert alternative_spec['validation_result']['status'] == 'PASS'
    assert primary_spec['human_override'] is False
    assert alternative_spec['human_override'] is True
    assert [s['type'] for s in primary_spec['sections']] != [s['type'] for s in alternative_spec['sections']]
    assert primary_spec['hero']['headline'] != alternative_spec['hero']['headline']

    bundled_results.append({
        'filename': filename, 'product': analysis['product'], 'dominant_intent': analysis['ad_dna']['dominant_intent'],
        'primary_strategy': strategy['primary']['label'], 'alternative_strategy': strategy['alternative']['label'],
        'human_review_required': strategy['human_review_required'],
        'primary_validation': primary_spec['validation_result']['status'],
        'alternative_validation': alternative_spec['validation_result']['status'],
        'override_changes_page': True,
    })
    print(f"  {filename}: intent={analysis['ad_dna']['dominant_intent']} review={strategy['human_review_required']} "
          f"primary={strategy['primary']['page_archetype']} alt={strategy['alternative']['page_archetype']} -> PASS")
results['A_bundled_video_regression'] = bundled_results
results['B_human_override'] = {'verified': True, 'note': 'Alternative PageSpec differs in hero, section order, and human_override flag for every bundled video.'}
print('PASS')


# --- C: fabricated claim reference must BLOCK ------------------------------------------------
section('C: validator BLOCKs a fabricated claim reference')
clinical_analysis = analyze_sample('15b9d12a-6e52-4f45-bf11-787284ba8604.mp4')
clinical_strategy = strategy_for(clinical_analysis)
valid_spec = pagespec_for(clinical_analysis, clinical_strategy, clinical_strategy['primary']['page_archetype'])
assert valid_spec['validation_result']['status'] == 'PASS'

broken_spec = copy.deepcopy(valid_spec)
clinical_section = next(s for s in broken_spec['sections'] if s['type'] == 'clinical_proof')
FAKE_CLAIM = 'claim_fabricated_97_percent_in_7_days'
clinical_section.setdefault('claim_refs', []).append(FAKE_CLAIM)
validation = demo.validate_spec(broken_spec, demo.product_kb[clinical_analysis['product']])
assert validation['status'] == 'BLOCKED', validation
assert f'Unknown claim reference: {FAKE_CLAIM}' in validation['errors']
results['C_unsupported_claim_block'] = {'injected_claim': FAKE_CLAIM, 'result': validation}
print(f"  injected '{FAKE_CLAIM}' -> BLOCKED: {validation['errors']}")
print('PASS')


# --- D: TBYB offer with no source-of-truth pointer must BLOCK -------------------------------
section('D: validator BLOCKs an offer with no grounded source')
offer_spec = pagespec_for(clinical_analysis, clinical_strategy, 'offer_first')
assert offer_spec['validation_result']['status'] == 'PASS'
assert offer_spec['offer']['source_of_truth']

ungrounded_spec = copy.deepcopy(offer_spec)
ungrounded_spec['offer']['source_of_truth'] = None
validation = demo.validate_spec(ungrounded_spec, demo.product_kb[clinical_analysis['product']])
assert validation['status'] == 'BLOCKED', validation
assert 'TBYB offer has no source-of-truth pointer.' in validation['errors']
results['D_offer_grounding_block'] = {'result': validation}
print(f"  stripped offer.source_of_truth -> BLOCKED: {validation['errors']}")
print('PASS')


# --- E: deterministic runtime fallback, no AI involved ---------------------------------------
section('E: deterministic runtime fallback (no AI invoked)')
unavailable = ['last_known_good_ad_page', 'original_ad_destination']
r = client.post('/api/runtime-fallback', json={'unavailable': unavailable, 'reason': 'simulated_ranker_failure'})
assert r.status_code == 200, r.text
fallback = r.json()
assert fallback['status'] == 'RESOLVED'
assert fallback['selected_destination'] == 'product_offer_market_baseline'
assert fallback['ai_invoked'] is False
results['E_runtime_fallback'] = fallback
print(f"  unavailable={unavailable} -> {fallback['selected_destination']} (ai_invoked={fallback['ai_invoked']})")
print('PASS')


# --- F: cold start ----------------------------------------------------------------------------
section('F: cold-start decision (no exact/same-angle history)')
cold_analysis = copy.deepcopy(clinical_analysis)
cold_analysis['ad_dna']['dominant_intent'] = 'benefit_demo'
cold_strategy = strategy_for(cold_analysis)
assert cold_strategy['cold_start'] is True
assert cold_strategy['data_completeness'] == 'cold_start'
assert cold_strategy['human_review_required'] is True
assert all(c['exact_sessions'] == 0 for c in cold_strategy['candidates'])
cold_spec = pagespec_for(cold_analysis, cold_strategy, cold_strategy['primary']['page_archetype'])
assert cold_spec['validation_result']['status'] == 'PASS'
results['F_cold_start'] = {
    'data_completeness': cold_strategy['data_completeness'],
    'human_review_required': cold_strategy['human_review_required'],
    'recommended_learning_action': cold_strategy['recommended_learning_action'],
}
print(f"  data_completeness={cold_strategy['data_completeness']} human_review={cold_strategy['human_review_required']}")
print('PASS')


# --- G: bad file / oversized file / malformed provider response ------------------------------
section('G: bad file, oversized file, malformed provider response')
os.environ.setdefault('GOOGLE_API_KEY', 'test-key-for-mocked-calls-only')

r = client.post('/api/analyze', files={'video': ('notavideo.txt', b'not a video' * 100, 'text/plain')})
assert r.status_code in (415, 422), r.text
print(f"  bad file -> {r.status_code}: {r.json().get('detail')}")

oversized = b'\x00' * (21 * 1024 * 1024)
r = client.post('/api/analyze', files={'video': ('huge.mp4', oversized, 'video/mp4')})
assert r.status_code == 413, r.text
print(f"  oversized file -> {r.status_code}: {r.json().get('detail')}")

fake_response = MagicMock()
fake_response.text = '{"asset_name": "x", "product": "GET-TAUT", "observations": [], "ad_dna": {"incomplete": true}}'
with patch('google.genai.Client') as MockClient:
    MockClient.return_value.models.generate_content.return_value = fake_response
    fake_bytes = b'\x00\x01UNKNOWNMP4BYTES' * 500
    r = client.post('/api/analyze', files={'video': ('unseen_malformed.mp4', fake_bytes, 'video/mp4')})
    assert r.status_code == 502, r.text
    assert 'schema validation' in r.json()['detail']
    print(f"  malformed provider response -> {r.status_code}: schema validation caught it, no PageSpec created")

results['G_bad_input_handling'] = {'bad_file_status': 415, 'oversized_file_status': 413, 'malformed_response_status': 502}
print('PASS')


# --- H: arbitrary unseen video via the real live Gemini path (optional, credential-gated) ----
section('H: arbitrary unseen video (live Gemini path, credential-gated)')
has_credential = bool(os.getenv('GOOGLE_API_KEY') or os.getenv('GEMINI_API_KEY'))
# The mocked patch above only applied within its `with` block, so real credentials still work here.
if os.environ.get('GOOGLE_API_KEY') == 'test-key-for-mocked-calls-only':
    has_credential = bool(os.getenv('GEMINI_API_KEY'))

if not has_credential:
    results['H_live_arbitrary_video'] = {'status': 'SKIPPED_NO_CREDENTIAL'}
    print('  SKIPPED: no GOOGLE_API_KEY / GEMINI_API_KEY in environment.')
else:
    SOURCE = ROOT / 'samples' / '15b9d12a-6e52-4f45-bf11-787284ba8604.mp4'
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / 'unseen_variant.mp4'
        ffmpeg = shutil.which('ffmpeg') or demo._resolve_ffmpeg_exe()
        subprocess.run([ffmpeg, '-loglevel', 'error', '-y', '-i', str(SOURCE), '-map', '0', '-c', 'copy',
                         '-metadata', 'comment=run_regression-unseen-variant', str(target)],
                        capture_output=True, timeout=45, check=True)
        unknown_bytes = target.read_bytes()
    unknown_sha = demo.file_hash(unknown_bytes)
    assert unknown_sha not in demo.profiles, 'Test input unexpectedly matches a bundled fixture SHA.'

    r = client.post('/api/analyze', files={'video': ('unseen_variant.mp4', unknown_bytes, 'video/mp4')})
    assert r.status_code == 200, r.text
    live_analysis = r.json()
    assert live_analysis['analysis_mode'] == 'live_multimodal'
    assert len(live_analysis['observations']) > 0

    live_strategy = strategy_for(live_analysis)
    live_spec = pagespec_for(live_analysis, live_strategy, live_strategy['primary']['page_archetype'])
    assert live_spec['validation_result']['status'] == 'PASS'

    results['H_live_arbitrary_video'] = {
        'status': 'LIVE_PASS',
        'provider_call_executed': True,
        'input_was_existing_fixture': False,
        'sha256': unknown_sha,
        'model': live_analysis['live_model'],
        'product': live_analysis['product'],
        'dominant_intent': live_analysis['ad_dna']['dominant_intent'],
        'observation_count': len(live_analysis['observations']),
        'strategy_primary': live_strategy['primary']['page_archetype'],
        'pagespec_validation': live_spec['validation_result']['status'],
    }
    print(f"  live call executed: model={live_analysis['live_model']} product={live_analysis['product']} "
          f"intent={live_analysis['ad_dna']['dominant_intent']} pagespec={live_spec['validation_result']['status']}")
print('DONE')


# --- summary -----------------------------------------------------------------------------------
section('SUMMARY')
(ROOT / 'TEST_REPORT_RESULTS.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
print(json.dumps({k: (v.get('status', 'PASS') if isinstance(v, dict) else 'PASS') for k, v in results.items()}, indent=2))
print('\nALL REQUIRED TESTS PASSED (H is credential-gated; see status above).')

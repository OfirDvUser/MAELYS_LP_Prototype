from pathlib import Path
import numpy as np
import pandas as pd

SEED=20260811
rng=np.random.default_rng(SEED)
products=['GET-DREAMY','GET-TAUT']
angles=['offer_social_proof','clinical_demo','launch_offer_demo','transformation','mechanism']
pages=['offer_first','proof_first','mechanism_first','story_first','benefit_first']
contexts=['new','returning']
devices=['mobile','desktop']

# Prototype-only assumptions. Deliberately modest and noisy.
match_bonus={
 'offer_social_proof': {'offer_first':0.012,'proof_first':0.009,'story_first':0.004,'benefit_first':0.003,'mechanism_first':0.001},
 'clinical_demo': {'proof_first':0.014,'mechanism_first':0.011,'benefit_first':0.004,'offer_first':0.002,'story_first':0.001},
 'launch_offer_demo': {'offer_first':0.011,'benefit_first':0.009,'mechanism_first':0.006,'proof_first':0.004,'story_first':0.002},
 'transformation': {'story_first':0.014,'proof_first':0.011,'benefit_first':0.003,'offer_first':0.002,'mechanism_first':0.003},
 'mechanism': {'mechanism_first':0.013,'proof_first':0.009,'benefit_first':0.004,'story_first':0.002,'offer_first':0.001}
}
base={'GET-DREAMY':0.043,'GET-TAUT':0.040}
rows=[]
for product in products:
 for angle in angles:
  for page in pages:
   for context in contexts:
    for device in devices:
     for rep in range(5):
      sessions=int(rng.integers(500,2500))
      cvr=base[product]+match_bonus[angle][page]
      cvr += 0.004 if context=='returning' else 0
      cvr += -0.002 if device=='desktop' else 0
      cvr += rng.normal(0,0.0045)
      cvr=float(np.clip(cvr,0.015,0.11))
      atc=float(np.clip(cvr*2.35 + rng.normal(0,0.007),0.04,0.30))
      purchases=int(rng.binomial(sessions,cvr))
      atcs=int(rng.binomial(sessions,atc))
      aov=float(np.clip(rng.normal(58 if product=='GET-DREAMY' else 61,7),35,95))
      ltv90=float(np.clip(aov*rng.normal(1.42 if context=='returning' else 1.28,0.12),aov,160))
      rows.append(dict(seed=SEED,source='SYNTHETIC_PROTOTYPE_ONLY',product=product,ad_angle=angle,page_archetype=page,customer_context=context,device=device,replicate=rep,sessions=sessions,atcs=atcs,purchases=purchases,aov=round(aov,2),ltv90=round(ltv90,2)))
df=pd.DataFrame(rows)
out=Path(__file__).parent/'data'/'synthetic_history.csv'
df.to_csv(out,index=False)
print(out, len(df), 'rows')

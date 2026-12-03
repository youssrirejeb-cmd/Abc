"""Protocole sur l'univers 1-10 Md$ (piste « petites sociétés »), thèmes neutralisés."""
import sys, pickle; sys.path.insert(0, '.')
import numpy as np, pandas as pd
from scanner.pipeline import make_context
from scanner import robustness as RB
from scanner.strategy import strategy_dates

ctx = make_context()
lab = RB.Lab(ctx, cache_dir='data/strategy_cache_sans_themes', excl_ndx=False)
apr, octo = strategy_dates((4,)), strategy_dates((10,))
lab.load(apr + octo)
KEYS = {'score': 'score', 'potentiel': 's_potential', 'croissance': 's_growth', 'qualite': 's_quality'}

def pool(d, lo=1e9, hi=1e10):
    return [r for r in lab.cache.get(d, []) if lo <= (r.get('market_cap') or 0) < hi and not r.get('structural')
            and r.get('score') is not None]

def picks(ds, key='score', top=20, lo=1e9, hi=1e10, worst=False, banned=frozenset()):
    out = {}
    for d in ds:
        p = [r for r in pool(d, lo, hi) if r['ticker'] not in banned and r.get(KEYS[key]) is not None]
        p.sort(key=lambda r: r[KEYS[key]], reverse=not worst)
        out[d] = [r['ticker'] for r in p[:top]]
    return out

pct = lambda x: f"{x * 100:.1f} %"
def show(lbl, r): print(f"  {lbl:42s} {r['valeur'] / 1000:8,.0f} k€ | {pct(r['tri'])} | médiane x{r['mediane_ligne']:.2f}")
rng = np.random.default_rng(0)
print('Univers moyen (1-10 Md$) :', round(np.mean([len(pool(d)) for d in apr])), 'sociétés/an')
B = {n: lab.bench(apr, tk) for n, tk in (('Nasdaq-100', 'QQQ'), ('Petites cap. IWM', 'IWM'), ('Moyennes cap. IJH', 'IJH'),
                                         ('S&P 500', 'SPY'), ('MSCI World', '^990100-USD-STRD'))}
for n, b in B.items(): print(f"  {n:42s} {b['valeur'] / 1000:8,.0f} k€ | {pct(b['tri'])}")
print('\nVariantes de classement (20 sociétés/an) :')
R = {}
for k in KEYS:
    R[k] = lab.run(picks(apr, k)); show(f'classement {k}', R[k])
base = R['score']

def rand_tris(ds, n, top=20):
    pools = {d: [r['ticker'] for r in pool(d)] for d in ds}
    t = []
    for _ in range(n):
        t.append(lab.run({d: list(rng.choice(p, size=min(top, len(p)), replace=False)) for d, p in pools.items()})['tri'])
    return np.array([x for x in t if x is not None])

print('\nT5 tirages aléatoires (10 000 x 20 titres) :')
tr = rand_tris(apr, 10000)
for k in KEYS:
    print(f"  {k:12s} centile {(tr < R[k]['tri']).mean() * 100:5.1f}")
print(f"  hasard : moyenne {pct(tr.mean())} | p95 {pct(np.percentile(tr, 95))} | p99.9 {pct(np.percentile(tr, 99.9))}")

print('\nT7 plateau (score) :')
for lbl, kw in (('bornes 0,8-8 Md$', dict(lo=8e8, hi=8e9)), ('bornes 1,2-12 Md$', dict(lo=1.2e9, hi=1.2e10)),
                ('top 16', dict(top=16)), ('top 24', dict(top=24)), ('top 50 (largeur)', dict(top=50))):
    show(lbl, lab.run(picks(apr, 'score', **kw)))

g = base['lignes'].assign(g=lambda x: x['valeur'] - x['investi']).groupby('ticker')['g'].sum().sort_values(ascending=False)
top3 = list(g.index[:3]); print('\nT8 meilleurs titres :', top3, '| part du gain total des 3 :', pct(g.iloc[:3].sum() / g.sum()))
show('sans le meilleur', lab.run(picks(apr, 'score', banned=frozenset(top3[:1]))))
s3 = lab.run(picks(apr, 'score', banned=frozenset(top3))); show('sans les 3 meilleurs', s3)
show('T10 les 20 PIRES scores', lab.run(picks(apr, 'score', worst=True)))
ok = [r for r in octo if r in lab.cache]
show('T13 achat en octobre', lab.run(picks(ok, 'score'))); print(f"  {'Nasdaq octobre':42s} {pct(lab.bench(ok)['tri'])} | IWM octobre {pct(lab.bench(ok, 'IWM')['tri'])}")

print('\nT15 découpage (centile vs hasard sur la même fenêtre) :')
res15 = {}
for name, (a, b_) in (('2012-2018', (2012, 2018)), ('2019-2022', (2019, 2022)), ('2023-2026', (2023, 2026))):
    ds = [d for d in apr if a <= int(d[:4]) <= b_]
    r = lab.run(picks(ds, 'score')); t = rand_tris(ds, 2000)
    c = (t < r['tri']).mean() * 100; res15[name] = c
    print(f"  {name}: stratégie {pct(r['tri'])} | hasard {pct(t.mean())} | Nasdaq {pct(lab.bench(ds)['tri'])} | IWM {pct(lab.bench(ds, 'IWM')['tri'])} | centile {c:.0f}")

fa = RB.factor_alpha(lab, picks(apr, 'score'))
print(f"\nT9 facteurs : alpha {pct(fa['alpha_annuel'])}/an, t = {fa['t_alpha']:.2f}, R² {fa['r2']:.2f} |",
      {k: (round(v['coef'], 2), round(v['t'], 1)) for k, v in fa['coefs'].items() if k != 'alpha'})

c1 = (tr < base['tri']).mean() * 100
crit = {'1. centile >= 95': c1 >= 95,
        '2. bat Nasdaq et IWM sans top 3': s3['tri'] > B['Nasdaq-100']['tri'] and s3['tri'] > B['Petites cap. IWM']['tri'],
        '3. alpha > 0, t > 3': fa['alpha_annuel'] > 0 and fa['t_alpha'] > 3,
        '4. centile >= 50 en 2019-22 et 2023-26': res15['2019-2022'] >= 50 and res15['2023-2026'] >= 50}
print('\nCRITÈRES :', {k: ('✅' if v else '❌') for k, v in crit.items()})
print('Achats (score) :', {d[:4]: v[:6] for d, v in picks(apr, 'score').items()})

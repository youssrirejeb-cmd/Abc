"""Surpondérer chaque année les « grands gagnants » : momentum 12 mois ou plus grosses capitalisations."""
import sys, json; sys.path.insert(0, '.')
import numpy as np, pandas as pd
from scanner.pipeline import make_context
from scanner import robustness as RB
from scanner.strategy import _irr, strategy_dates

ctx = make_context(); lab = RB.Lab(ctx, cache_dir='data/strategy_cache_sans_themes', excl_ndx=False)
today = lab.today
c = json.load(open('data/ndx_changes.json')); cur = set(c['current']); rev = c['rev_date']
def ndx_members(d):
    s = set(cur)
    for dt, add, rem in c['changes']:
        if rev >= dt > d:
            if add: s.discard(add)
            if rem: s.add(rem)
    return {RB.RENAMES.get(t, t) for t in s}
comp = ctx.store.companies_df(active_only=False); live = set(comp.loc[comp['in_ndx'] == 1, 'ticker'])

def mom(t, d):
    px = ctx.prices(t, cache=True)
    if px is None: return None
    d = np.datetime64(d); i1, i0 = px.idx(d - np.timedelta64(30, 'D')), px.idx(d - np.timedelta64(365, 'D'))
    if i0 < 0 or i1 < 0 or px.first_date > d - np.timedelta64(365, 'D') or px.dates[-1] < d - np.timedelta64(10, 'D'): return None
    return px.adj[i1] / px.adj[i0] - 1

def ndx_at(d): return ndx_members(d) if d < '2026-06-01' else live
def pick_mom_ndx(d, n):
    m = [(t, mom(t, d)) for t in ndx_at(d)]; m = [x for x in m if x[1] is not None]
    return [t for t, _ in sorted(m, key=lambda x: -x[1])[:n]]
def coverage(d):
    mem = ndx_at(d); ok = sum(1 for t in mem if mom(t, d) is not None); return ok, len(mem)
def pick_big(d, n, universe):
    rows = lab.cache.get(d, [])
    if universe == 'ndx':
        mem = ndx_at(d); rows = [r for r in rows if r['ticker'] in mem]
    rows = [r for r in rows if (r.get('market_cap') or 0) >= 1e10]
    return [r['ticker'] for r in sorted(rows, key=lambda r: -r['market_cap'])[:n]]
def pick_mom_big(d, n):
    rows = [r for r in lab.cache.get(d, []) if (r.get('market_cap') or 0) >= 1e10]
    m = [(r['ticker'], mom(r['ticker'], d)) for r in rows]; m = [x for x in m if x[1] is not None]
    return [t for t, _ in sorted(m, key=lambda x: -x[1])[:n]]

def hold_forever(picks):
    return lab.run(picks)
def rotate(picks, amount=5000.0):
    ds = sorted(picks); v = 0.0; held = []
    for i, d in enumerate(ds):
        if held:  # vendre l'ancien lot
            v = sum(v / len(held) * (lab.growth(t, ds[i - 1], d) or 1.0) for t in held)
        v += amount; held = picks[d] or held
    v = sum(v / len(held) * (lab.growth(t, ds[-1], today) or 1.0) for t in held)
    return {'valeur': v, 'tri': _irr([(d, amount) for d in ds], v, today)}

def fmt(r): return f"{r['valeur'] / 1000:7,.0f} k€ | {r['tri'] * 100:5.1f} %/an"
apr20 = [f"{y}-04-01" for y in range(2007, 2027)]
apr12 = strategy_dates((4,)); lab.load(apr12)
print('Couverture des membres du Nasdaq-100 avec historique de cours :',
      {d[:4]: '%d/%d' % coverage(d) for d in apr20[::4]})
for title, ds in (('20 ANS (avril 2007-2026, 20 versements de 5 000 € = 100 000 €)', apr20),
                  ('14 ANS (avril 2012-2026, 15 versements = 75 000 €)', apr12)):
    print('\n' + title)
    print(f"  {'ETF Nasdaq-100 (QQQ)':55s} {fmt(lab.bench(ds, 'QQQ'))}")
    print(f"  {'ETF S&P 500 (SPY)':55s} {fmt(lab.bench(ds, 'SPY'))}")
    if ds[0] >= '2012': print(f"  {'MSCI World':55s} {fmt(lab.bench(ds, '^990100-USD-STRD'))}")
    for n in (3, 5):
        p = {d: pick_mom_ndx(d, n) for d in ds}
        print(f"  {f'Nasdaq : {n} meilleures perf. 12 mois, on garde tout':55s} {fmt(hold_forever(p))}")
        print(f"  {f'Nasdaq : {n} meilleures perf. 12 mois, remplacées chaque année':55s} {fmt(rotate(p))}")
        if ds[0] >= '2012':
            for lbl, f in ((f'Nasdaq : {n} plus grosses capitalisations', lambda d: pick_big(d, n, 'ndx')),
                           (f'Grandes US : {n} plus grosses capitalisations', lambda d: pick_big(d, n, 'all')),
                           (f'Grandes US : {n} meilleures perf. 12 mois', lambda d: pick_mom_big(d, n))):
                p2 = {d: f(d) for d in ds}
                print(f"  {lbl + ', on garde tout':55s} {fmt(hold_forever(p2))}")
                print(f"  {lbl + ', remplacées':55s} {fmt(rotate(p2))}")
# Robustesse de la meilleure idée sur 20 ans : sans le meilleur titre, et hasard
print('\nRobustesse (20 ans, Nasdaq, 5 meilleures perf., on garde tout) :')
p5 = {d: pick_mom_ndx(d, 5) for d in apr20}; base = hold_forever(p5)
g = base['lignes'].assign(g=lambda x: x['valeur'] - x['investi']).groupby('ticker')['g'].sum().sort_values(ascending=False)
print('  part du gain des 3 meilleurs titres :', list(g.index[:3]), f"{g.iloc[:3].sum() / g.sum() * 100:.0f} %")
for k_ in (1, 3):
    ban = set(g.index[:k_])
    pb = {d: [t for t in pick_mom_ndx(d, 5 + k_) if t not in ban][:5] for d in apr20}
    print(f"  sans les {k_} meilleurs : {fmt(hold_forever(pb))}")
rng = np.random.default_rng(0); tri = []
mems = {d: [t for t in ndx_at(d) if mom(t, d) is not None] for d in apr20}
for _ in range(2000):
    tri.append(hold_forever({d: list(rng.choice(m, 5, replace=False)) for d, m in mems.items()})['tri'])
tri = np.array([t for t in tri if t is not None])
print(f"  5 membres du Nasdaq au hasard : moyenne {tri.mean() * 100:.1f} %/an | p95 {np.percentile(tri, 95) * 100:.1f} % | centile de la stratégie {(tri < base['tri']).mean() * 100:.0f}")
print('  achats :', {d[:4]: p5[d] for d in apr20})
for a, b in (('2007', '2014'), ('2015', '2020'), ('2021', '2026')):
    ds = [d for d in apr20 if a <= d[:4] <= b]
    print(f"  période {a}-{b} : stratégie {hold_forever({d: p5[d] for d in ds})['tri'] * 100:.1f} % | QQQ {lab.bench(ds)['tri'] * 100:.1f} %")

print('\nRobustesse (20 ans, Nasdaq, 3 meilleures perf., remplacées chaque année) :')
p3 = {d: pick_mom_ndx(d, 3) for d in apr20}; b3 = rotate(p3)
contrib = {}
ds = sorted(p3)
for i, d in enumerate(ds):
    end = ds[i + 1] if i + 1 < len(ds) else today
    for t in p3[d]:
        contrib.setdefault(t, []).append(lab.growth(t, d, end) or 1.0)
best = sorted(contrib, key=lambda t: -np.prod(contrib[t]))[:3]
print('  titres ayant le plus rapporté :', best)
for k_ in (1, 3):
    ban = set(best[:k_]); pb = {d: [t for t in pick_mom_ndx(d, 3 + k_) if t not in ban][:3] for d in apr20}
    print(f"  sans les {k_} meilleurs : {fmt(rotate(pb))}")
tr = np.array([rotate({d: list(rng.choice(m, 3, replace=False)) for d, m in mems.items()})['tri'] for _ in range(2000)])
print(f"  3 membres au hasard, remplacés chaque année : moyenne {tr.mean() * 100:.1f} % | p95 {np.percentile(tr, 95) * 100:.1f} % | centile {(tr < b3['tri']).mean() * 100:.0f}")
for a, b in (('2007', '2014'), ('2015', '2020'), ('2021', '2026')):
    ds_ = [d for d in apr20 if a <= d[:4] <= b]
    print(f"  période {a}-{b} : stratégie {rotate({d: p3[d] for d in ds_})['tri'] * 100:.1f} % | QQQ {lab.bench(ds_)['tri'] * 100:.1f} %")

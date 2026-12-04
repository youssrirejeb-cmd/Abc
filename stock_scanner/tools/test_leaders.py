"""Règle « leader mondial d'un marché en forte croissance », 3 par an, jamais de vente."""
import sys; sys.path.insert(0, '.')
import numpy as np, pandas as pd
from scanner.pipeline import make_context
from scanner import robustness as RB
from scanner.strategy import strategy_dates

ctx = make_context(); lab = RB.Lab(ctx, cache_dir='data/strategy_cache_sans_themes', excl_ndx=False)
apr = strategy_dates((4,)); lab.load(apr)
comp = ctx.store.companies_df(active_only=False).set_index('ticker')
Y = np.timedelta64(365, 'D')
FUND = {}
def fund(t):
    if t not in FUND:
        c = comp.loc[t].to_dict() | {'ticker': t} if t in comp.index else None
        FUND[t] = ctx.fundamentals(c) if c else None
    return FUND[t]

INFO = {}
def info(d):
    """Pour chaque société de l'univers (>= 1 Md$) : industrie, CA, CA il y a 3 ans, marge op."""
    if d in INFO: return INFO[d]
    D = np.datetime64(d); rows = []
    for r in lab.cache.get(d, []):
        t = r['ticker']; f = fund(t)
        if f is None or t not in comp.index: continue
        rev, _ = f.ttm('revenue', D); rev3, _ = f.ttm('revenue', D - 3 * Y); op, _ = f.ttm('operating_income', D)
        if not rev or rev <= 0: continue
        rows.append({'ticker': t, 'industry': comp.at[t, 'industry'], 'rev': rev, 'rev3': rev3, 'op': op,
                     'mcap': r.get('market_cap') or 0, 'val': r.get('s_valuation'), 'structural': r.get('structural')})
    df = pd.DataFrame(rows).dropna(subset=['industry'])
    g = df.dropna(subset=['rev3']).groupby('industry').agg(n=('ticker', 'count'), r=('rev', 'sum'), r3=('rev3', 'sum'))
    g = g[g.n >= 4]; g['ind_growth'] = (g.r / g.r3) ** (1 / 3) - 1
    df = df.merge(g[['ind_growth']], left_on='industry', right_index=True, how='left')
    df['leader'] = df.groupby('industry')['rev'].transform('max') == df['rev']
    INFO[d] = df
    return df

def picks(d, n=3, growth_min=0.10, val_min=40, filters=True, banned=frozenset()):
    df = info(d)
    x = df[df.leader & (df.mcap >= 1e10) & ~df.ticker.isin(banned)]
    if filters:
        x = x[(x.ind_growth >= growth_min) & (x.op > 0) & (x.val.fillna(0) >= val_min) & (x.structural != True)]
    return x.sort_values('ind_growth', ascending=False).ticker.head(n).tolist()

f = lambda r: f"{r['valeur'] / 1000:6,.0f} k€ | {r['tri'] * 100:5.1f} %/an"
P = {d: picks(d) for d in apr}; base = lab.run(P)
QQQ = lab.bench(apr)
print('75 000 € versés (5 000 €/an, avril 2012-2026) :')
print('  TA RÈGLE (3 leaders, jamais de vente)        ', f(base), f"| médiane par ligne x{base['mediane_ligne']:.2f}")
print('  ETF Nasdaq-100                               ', f(QQQ))
print('  ETF S&P 500                                  ', f(lab.bench(apr, 'SPY')))
print('  MSCI World                                   ', f(lab.bench(apr, '^990100-USD-STRD')))
print('  Variante : leaders sans les filtres          ', f(lab.run({d: picks(d, filters=False) for d in apr})))
print('  Variante : 5 leaders                         ', f(lab.run({d: picks(d, n=5) for d in apr})))
print('  Variante : marché >= 15 %/an                 ', f(lab.run({d: picks(d, growth_min=0.15) for d in apr})))
print('  Variante : marché >= 5 %/an                  ', f(lab.run({d: picks(d, growth_min=0.05) for d in apr})))
print('  Variante : sans filtre de prix               ', f(lab.run({d: picks(d, val_min=0) for d in apr})))
g = base['lignes'].assign(g=lambda x: x['valeur'] - x['investi']).groupby('ticker')['g'].sum().sort_values(ascending=False)
top3 = list(g.index[:3]); print('\nMeilleurs titres :', top3, f"(part du gain {g.iloc[:3].sum() / g.sum() * 100:.0f} %)")
s1 = lab.run({d: picks(d, banned=frozenset(top3[:1])) for d in apr}); s3 = lab.run({d: picks(d, banned=frozenset(top3)) for d in apr})
print('  sans le meilleur   ', f(s1)); print('  sans les 3 meilleurs', f(s3))
rng = np.random.default_rng(0)
pools = {d: [r['ticker'] for r in lab.cache[d] if (r.get('market_cap') or 0) >= 1e10] for d in apr}
tr = np.array([lab.run({d: list(rng.choice(p, 3, replace=False)) for d, p in pools.items()})['tri'] for _ in range(2000)])
cent = (tr < base['tri']).mean() * 100
print(f"\n3 sociétés >= 10 Md$ au hasard : moyenne {tr.mean() * 100:.1f} % | p95 {np.percentile(tr, 95) * 100:.1f} % | ta règle au centile {cent:.0f}")
per = {}
for a, b in (('2012', '2018'), ('2019', '2022'), ('2023', '2026')):
    ds = [d for d in apr if a <= d[:4] <= b]; s = lab.run({d: P[d] for d in ds})['tri']; q = lab.bench(ds)['tri']; per[a] = (s, q)
    print(f"  {a}-{b} : ta règle {s * 100:.1f} % | Nasdaq {q * 100:.1f} %")
crit = {'1. bat le Nasdaq': base['tri'] > QQQ['tri'], '2. centile >= 95': cent >= 95,
        '3. bat le Nasdaq sans top 3': s3['tri'] > QQQ['tri'],
        '4. bat le Nasdaq 2019-22 et 2023-26': per['2019'][0] > per['2019'][1] and per['2023'][0] > per['2023'][1]}
print('\nCRITÈRES :', {k: '✅' if v else '❌' for k, v in crit.items()})
print('\nAchats :')
for d in apr:
    df = info(d); x = df[df.ticker.isin(P[d])]
    print(f"  {d[:4]} : " + ', '.join(f"{t} ({x.loc[x.ticker == t, 'industry'].iat[0]}, marché {x.loc[x.ticker == t, 'ind_growth'].iat[0] * 100:+.0f}%/an)" for t in P[d]))

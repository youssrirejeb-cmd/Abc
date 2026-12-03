import sys, json, pickle; sys.path.insert(0,'.')
from scanner.pipeline import make_context
from scanner import robustness as RB
ctx=make_context()
R=RB.run_protocol(ctx, n_random=int(sys.argv[1]) if len(sys.argv)>1 else 10000, progress=lambda m: print('  ..',m,flush=True), cache_dir=sys.argv[2] if len(sys.argv)>2 else 'data/strategy_cache', excl_ndx=(sys.argv[3]!='0') if len(sys.argv)>3 else True)
pickle.dump(R,open('data/protocol_results_'+('ndx' if len(sys.argv)>3 and sys.argv[3]=='0' else 'base')+'.pkl','wb'))
p=lambda x: 'n.d.' if x is None else f"{x*100:.1f} %"
k=lambda x: f"{x/1000:,.0f} k€"
acc=R['precision_reconstitution']
print('\nPrécision reconstitution Nasdaq-100 (2019-2026):', {d:f"{v['communs']}/{v['reels']}" for d,v in list(acc.items())[:12]})
S=R['strategie']; B=R['benchmarks']
print(f"\nSTRATÉGIE (avril, hors Nasdaq-100 à la date, coûts déduits): {k(S['valeur'])} | TRI {p(S['tri'])} | médiane par ligne x{S['mediane_ligne']:.2f}")
for n,b in B.items(): print(f"   {n}: {k(b['valeur'])} | TRI {p(b['tri'])}")
t=R['T3_variante_exclusion_inverse']; print(f"T3 variante exclusion inversée: {k(t['valeur'])} | {p(t['tri'])}")
a=R['T5_aleatoire']; print(f"T5 aléatoire ({a['taille_univers_moy']:.0f} candidats/an): stratégie au centile {a['centile_strategie']:.1f} | moy {p(a['moyenne'])} p50 {p(a['p50'])} p95 {p(a['p95'])} p99 {p(a['p99'])} p99.9 {p(a['p99_9'])}")
print(f"T6 seuil corrigé: centile requis {R['T6_seuil_corrige']['centile_requis']:.1f}")
for n,v in R['T7_plateau'].items(): print(f"T7 {n}: {k(v['valeur'])} | {p(v['tri'])}")
print('T8 meilleurs:',R['T8_meilleurs'])
for n in ('T8_sans_top1','T8_sans_top3','T10_pires'):
    v=R[n]; print(f"{n}: {k(v['valeur'])} | {p(v['tri'])} | médiane x{v['mediane_ligne']:.2f}")
for n,v in R['T13_mois'].items(): print(f"T13 {n}: stratégie {p(v['strategie']['tri'])} vs Nasdaq {p(v['nasdaq']['tri'])}")
for n,v in R['T15_periodes'].items(): print(f"T15 {n}: stratégie {p(v['strategie']['tri'])} | Nasdaq {p(v['nasdaq']['tri'])} | aléatoire moyen {p(v['aleatoire_moyen'])} | centile {v['centile_vs_aleatoire']:.0f}")
f=R['T9_facteurs']; print('T9:', {kk:(round(vv,3) if isinstance(vv,float) else vv) for kk,vv in f.items() if kk!='coefs'}); print('   ', {kk:(round(v['coef'],2),round(v['t'],1)) for kk,v in f.get('coefs',{}).items()})
r=R['T14_rappel']; print('T14:', {kk:v for kk,v in r.items() if kk!='liste'}); print('   ', [(x['ticker'],x['multiple'],x['capi_2012_Md'],'U' if x['dans_univers'] else '-','N' if x['au_nasdaq100'] else '-','A' if x['achete'] else '-') for x in r['liste'][:25]])
print('Achats:', {d[:4]:v for d,v in R['achats'].items()})

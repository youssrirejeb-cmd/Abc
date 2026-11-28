# Scanner « futurs grands gagnants » — guide d'installation et d'utilisation

Outil local d'aide à la décision pour l'investisseur **long terme** (5 à 15 ans). Il analyse automatiquement
plusieurs milliers de sociétés cotées : grandes, moyennes et petites, dans les indices ou non, y compris celles qui
ont chuté ou qui stagnent. Il fait ressortir celles qui ont une activité solide, un avantage
concurrentiel et un potentiel que **le cours n'intègre pas encore**, comme Nvidia en 2014-2015.

> ⚠ Aucun outil ne peut prédire le prochain Nvidia. Le scanner sert à **trier** le marché et à dire **pourquoi** une
> société mérite d'être étudiée. Ce n'est pas un conseil en investissement : vérifiez toujours dans les rapports annuels.

---

## 1. Installation

Prérequis : **Python 3.10+** (testé avec 3.13) et une connexion Internet.

```bash
cd stock_scanner
python -m venv .venv
# Windows : .venv\Scripts\activate      macOS / Linux : source .venv/bin/activate
pip install -r requirements.txt
```

Ouvrez `config/config.yaml` et remplacez la ligne `sec_user_agent` par **votre nom et votre e-mail**. La SEC
l'exige pour accéder gratuitement à ses données. Exemple : `"Jean Dupont jean.dupont@mail.fr"`.

### Sources de données (gratuites, sans clé)
| Source | Données |
|---|---|
| **SEC EDGAR** (XBRL companyfacts, frames) | Comptes de toutes les sociétés cotées aux États-Unis, ADR étrangères comprises, depuis 2009, **avec la date de dépôt de chaque chiffre** (backtest sans biais d'anticipation) |
| **Yahoo Finance** (`yfinance`) | Cours depuis l'introduction en Bourse, splits, dividendes, secteur, pays, description, PER prévisionnel, consensus des analystes, comptes des sociétés non américaines (4-5 ans), taux de change |
| **Wikipédia** | Composition actuelle du S&P 500 et du Nasdaq-100 |
| **Claude (optionnel)** | Analyse stratégique qualitative : position concurrentielle, dépendance clients, risques réglementaires. Variable `ANTHROPIC_API_KEY` requise |

---

## 2. Démarrage rapide

```bash
streamlit run app.py
```
L'application s'ouvre dans le navigateur (http://localhost:8501). Cliquez sur **« ▶ Analyse complète »** dans la barre
latérale.

Le premier lancement télécharge environ 6 000 historiques de cours, puis les comptes SEC et les métadonnées d'environ
3 000 sociétés de plus de 300 M$. Comptez **45 à 90 minutes**. Les lancements suivants sont beaucoup plus rapides : les
comptes ne sont retéléchargés que tous les 30 jours et les métadonnées tous les 7 jours.

Tout est aussi disponible en ligne de commande :

```bash
python run_scan.py full --max 300        # premier essai rapide (300 plus grandes sociétés + indices)
python run_scan.py full                  # univers complet
python run_scan.py analyze               # recalcul des scores sans retéléchargement (après un changement de config)
python run_scan.py top -n 40             # meilleures sociétés du dernier run
python run_scan.py backtest --start 2012 --end 2024 --top 20
python run_scan.py rank AMD 2015 2017 --semiannual   # rang d'une société à ces dates (point-in-time)
python run_scan.py study                 # gagnants historiques vs échecs
python run_scan.py watch add NVDA --conviction 5 --note "Thèse IA" --target 120
python run_scan.py schedule --every 24   # exécution automatique toutes les 24 h
python -m pytest tests                   # tests
```

### Automatisation
* **Intégrée** : `python run_scan.py schedule --every 24` (laisser tourner).
* **Planificateur du système** (recommandé) :
  * Linux / macOS (`crontab -e`) : `30 6 * * 1-5 cd /chemin/stock_scanner && .venv/bin/python run_scan.py full`
  * Windows : Planificateur de tâches → action `C:\chemin\stock_scanner\.venv\Scripts\python.exe run_scan.py full`,
    dossier de départ `C:\chemin\stock_scanner`.

Chaque run met à jour les données, recalcule les scores, détecte les nouvelles opportunités et les changements
importants, alimente la page Alertes et envoie les alertes par e-mail ou webhook si vous l'avez configuré.

---

## 3. Guide d'utilisation

### Tableau de bord
Nombre de sociétés analysées, opportunités détectées, sociétés en profil B (type Nvidia 2015) et en profil F
(retournement), meilleures opportunités, répartition par secteur, par pays et par profil.

### Opportunités
Tableau filtrable par score, risque, baisse depuis le sommet, profil, secteur, pays, capitalisation et indice (dont
« hors S&P 500 et Nasdaq-100 »). Il est triable et exportable en CSV. Sélectionnez une ligne pour ouvrir la fiche.

### Fiche entreprise
| Onglet | Contenu |
|---|---|
| Scores | Radar des sous-scores, **explication** des points forts et faibles, détail indicateur par indicateur, taux de couverture des données |
| Cours | Historique sur 5, 10 et 15 ans ou depuis l'origine (log), plus haut historique, performances, drawdown, splits et reverse splits |
| Finances | CA, bénéfice net, FCF, marges, nombre d'actions, tableau des indicateurs |
| Valorisation | Historique des P/S, PER, EV/EBITDA et EV/FCF sur 15 ans avec médiane. Position dans l'historique, face aux concurrents et face à la **croissance implicite** |
| Concurrents | Sociétés de la même industrie, de taille proche. Indicateurs d'avantage concurrentiel et thèmes séculaires |
| Baisse & rebond | **Diagnostic de la baisse**, avec la décomposition CA / multiple / dilution. Raisons d'un rebond, catalyseurs, risques |
| Scénarios | Pessimiste, central et optimiste à 5, 10 et 15 ans. Conditions d'un x2, x3, x5 ou x10 et leur réalisme |
| Stratégie (IA) | Analyse qualitative générée par Claude (optionnelle, mise en cache, à vérifier) |
| Watchlist | Ajout avec **note de conviction 1 à 5**, note, prix cible et seuils d'alerte. Évolution des scores |

### Watchlist et note de conviction
La note de conviction (1 à 5, 3 = neutre) entre dans l'analyse via un **score personnalisé** :
`score personnalisé = score global + (conviction − 3) × 4 points` (réglable : `scoring.conviction_points_per_level`).
Le score global **objectif** n'est jamais modifié et les deux sont affichés côte à côte. Le tableau des opportunités
peut être trié sur le score personnalisé. Les sociétés de la watchlist reçoivent aussi en priorité les estimations
des analystes et déclenchent des alertes : prix cible atteint, seuils de baisse, seuils de score.

### Backtest
Choisissez la période, le nombre de sociétés, la capitalisation minimale, le mode de sélection (meilleurs scores,
opportunités, un profil) et les sociétés à suivre. Résultats affichés :
* rendement annualisé, rendement total, drawdown maximal, volatilité et Sharpe, comparés au **Nasdaq-100 (QQQ)**, au
  **S&P 500 (SPY)** et au **MSCI World**,
* taux de réussite (périodes et lignes battant le S&P 500, à 3, 5 et 10 ans), nombre de x2, x5 et x10,
* **rang des sociétés suivies** à chaque date (par exemple le rang d'AMD en 2015 et 2017) avec l'explication du score,
* la liste complète des sélections et le taux de couverture de l'univers historique.

### Gagnants historiques
Indicateurs point-in-time de Nvidia, AMD, Broadcom, Netflix, Microsoft, Apple, Amazon, ASML, etc. **avant** leur
envolée, comparés à ceux de sociétés prometteuses qui ont échoué (Intel, GoPro, Peloton, Zoom, Teladoc, BlackBerry,
GE, Plug Power, etc.). Une page classe les sociétés actuelles par **ressemblance aux gagnants moins ressemblance aux
échecs**.

---

## 4. Méthode

### 4.1 Indicateurs (point-in-time)
Pour chaque société et chaque date, le moteur reconstitue **ce qui était publié à cette date** :
* **Cours** : cours actuel, plus haut historique, drawdown, performances sur 1, 3, 5, 10 et 15 ans (dividendes
  réinvestis), volatilité. La capitalisation est calculée avec le cours réellement coté et le nombre d'actions publié,
  ce qui intègre splits et dilution.
* **Finances** sur 12 mois glissants (dernier exercice + cumul trimestriel) : CA et croissance (1 an, 3, 5 et 10 ans,
  accélération, régularité), marges brute, opérationnelle, nette et FCF et leur évolution, ROIC, ROE, R&D, dette,
  trésorerie, couverture des intérêts, dilution, croissance du BPA.
* **Valorisation** : PER, PER prévisionnel, P/S, EV/CA, EV/EBITDA, EV/FCF, rendement FCF. Elle est comparée à
  l'historique sur 10 ans (percentile), aux concurrents (percentile dans l'industrie) et à la croissance future via un
  **DCF inversé**. Celui-ci calcule la croissance annuelle du CA sur 10 ans que le cours actuel suppose.
  **L'écart entre la croissance attendue et la croissance implicite** est le signal clé du profil Nvidia 2015 : le
  marché anticipait alors presque 0 %.

### 4.2 Scores (0-100), tous expliqués
| Score | Contenu |
|---|---|
| Qualité | marges, ROIC, marge FCF, régularité, dilution |
| Solidité financière | dette nette/EBITDA, couverture des intérêts, liquidité, FCF/autonomie, fonds propres |
| Valorisation | rendement FCF, EV/CA ajusté de la marge brute, PER, PER prévisionnel, EV/EBITDA, historique, concurrents, écart de croissance |
| Croissance | CA 3 ans et 1 an, BPA, évolution des marges, consensus N+1 |
| Potentiel | thème séculaire, R&D, scalabilité, écart de croissance, accélération, marge de progression liée à la taille, levier opérationnel |
| Avantage concurrentiel | niveau et stabilité de la marge brute, persistance du ROIC, rang dans l'industrie, poids de la R&D |
| Décote | baisse depuis le sommet, **comptée seulement si qualité et solidité sont là, et annulée si la baisse est structurelle** |
| Catalyseurs | accélération, amélioration des marges, révisions des analystes, fondamentaux en hausse et cours en retard |
| Risque | dette, autonomie, dilution, volatilité, baisse du CA, pertes, taille, réglementation, valorisation, baisse structurelle |

Le score global est une moyenne pondérée réglable (le risque compte via 100 − risque), avec une pénalité en cas de
déclin structurel. Les indicateurs manquants sont exclus : un score fondé sur peu de données est ramené vers 50 et le
taux de couverture est affiché.

### 4.3 Pourquoi a-t-elle baissé ?
La variation du cours depuis le sommet est décomposée en **variation du CA + variation du multiple P/S − dilution**.
La baisse est ensuite classée parmi : *compression du multiple* (fondamentaux intacts), *bulle dégonflée*, *creux
cyclique*, *pression sur les marges*, *dégradation fondamentale*, *dilution* ou *détresse financière*. Les trois
dernières sont **structurelles** : aucune décote n'est alors comptée comme une opportunité.

### 4.4 Profils détectés (seuils dans `config.yaml → detection.profiles`)
| Profil | Règle principale |
|---|---|
| **A · Leader délaissé** | capitalisation ≥ 10 Md$, qualité et avantage concurrentiel ≥ 60, baisse ≥ 30 %, baisse non structurelle |
| **B · Potentiel sous-estimé** (type Nvidia 2014-2015) | société établie (≥ 2 Md$), thème porteur, potentiel ≥ 65, qualité ≥ 55, valorisation ≥ 45, croissance implicite < croissance attendue |
| **C · En transformation** | accélération du CA ou expansion des marges, sur un thème porteur |
| **D · Future dominante** | croissance ≥ 70, avantage concurrentiel ≥ 60, marge brute ≥ 50 %, CA +20 %/an sur 3 ans |
| **E · Récupération** | baisse ≥ 50 %, bilan solide, qualité correcte, CA stable, baisse non structurelle |
| **F · Retournement** | CA qui **réaccélère** (≥ +5 % sur 1 an) **après plusieurs années de baisse** (CAGR des 3 années précédentes ≤ 0 ou au moins 2 années de recul), **marges qui remontent**, **R&D maintenue** (pas de coupe > 5 % sur 1 an, ni > 15 % sur 3 ans sauf si elle repart à la hausse ≥ +5 %, R&D ≥ 3 % du CA), **trésorerie suffisante** (dette nette/EBITDA ≤ 2,5, ou ≥ 2 ans d'autonomie, ou FCF positif et liquidité ≥ 1,2) |

Les sociétés du profil F sont classées entre elles par un **score de retournement**, hors score global : reprise
et accélération du CA, remontée des marges, R&D, valorisation basse, sécurité financière. Le secteur financier est exclu
des profils B, C et D, car ses ratios ne sont pas comparables. Le risque pays (Chine, Russie…) retire des points au
score global (`scoring.country_risk_penalty`).

### 4.5 Scénarios et objectifs x2 à x10
Trois scénarios à 5, 10 et 15 ans sont construits à partir du CA, de la croissance historique et du consensus, avec
une croissance qui décroît vers 3 %. La marge nette converge vers une cible plafonnée par la marge brute et le PER de
sortie dépend de la croissance restante (borné entre 10 et 35). La dilution est intégrée.
Pour chaque objectif (x2, x3, x5, x10) et chaque horizon, l'outil calcule le **CA, la croissance, la marge et la
valorisation nécessaires**. Il les compare aux **taux de base empiriques**, c'est-à-dire à la part des sociétés de
taille comparable de la base qui ont réellement atteint cette croissance. Un objectif qui exige plus de 45 % de
croissance annuelle ou une capitalisation supérieure à 1,5 fois la plus grande société mondiale est déclaré
**irréaliste**.

### 4.6 Backtest et biais
* **Biais d'anticipation** : seuls les comptes *déposés* avant la date sont utilisés (date « filed » de la SEC), avec les
  cours jusqu'à cette date. Les thèmes sont détectés sur le seul libellé d'industrie, car la description actuelle
  d'une société parle de ses succès récents. Les estimations d'analystes ne sont pas utilisées, faute d'historique
  gratuit.
* **Biais du survivant** : la base inclut les cas d'échecs connus. Pour les radiations, une chute avant la radiation
  compte comme une perte totale, sinon la sortie se fait au dernier cours (cas typique d'une acquisition). Les sources
  gratuites ne fournissent **pas** les cours des sociétés disparues : le rapport mesure donc la **couverture de
  l'univers historique**, c'est-à-dire la part des sociétés de l'époque présentes dans la base. Des historiques peuvent
  être importés avec `scanner.backtest.import_delisted_prices`.
* Dividendes, splits et dilutions sont inclus via les cours ajustés et le nombre d'actions publié.

---

## 5. Configuration
Tout se règle dans `config/config.yaml`, qui est commenté. Les réglages faits dans l'application vont dans
`config/config.local.yaml`.
* **Univers** : bourses, capitalisation minimale, nombre maximal de sociétés, tickers internationaux (Euronext,
  Xetra, Tokyo, Séoul…) et cas d'échecs.
* **Limites des API** : requêtes par seconde (SEC ≤ 10/s), taille des lots, fréquence de rafraîchissement. Toutes les
  requêtes sont relancées avec un délai croissant. Une donnée manquante n'arrête jamais l'analyse : l'indicateur est
  exclu et la couverture baisse.
* **Thèmes séculaires** : mots-clés et intensité du vent porteur. C'est l'endroit où exprimer vos convictions
  sectorielles.
* **Alertes** : e-mail SMTP (mot de passe lu dans la variable `SCANNER_SMTP_PASSWORD`) et/ou webhook (ntfy.sh, Discord,
  Slack).
* **IA** : `llm.model` (défaut `claude-opus-5-5`), `llm.effort`.

## 6. Architecture
```
stock_scanner/
├── app.py                    # 8. Interface Streamlit
├── run_scan.py               # Ligne de commande / automatisation
├── config/config.yaml        # Paramètres
├── scanner/
│   ├── collect/              # 1. Collecte : universe.py, prices.py, sec.py, yahoo.py, http.py (débit, reprises)
│   ├── cleaning.py           # 2. Nettoyage : faits XBRL → tableaux, devises → USD, cours aberrants
│   ├── analysis/
│   │   ├── fundamentals.py   # moteur point-in-time (TTM, bilan, restatements)
│   │   ├── prices.py         # indicateurs boursiers
│   │   ├── features.py       # 3-4. Analyse financière et de valorisation (DCF inversé)
│   │   ├── qualitative.py    # thèmes, diagnostic des baisses, rebond, catalyseurs, risques
│   │   └── scenarios.py      # scénarios 5/10/15 ans, objectifs x2-x10, taux de base
│   ├── scoring.py            # 5. Scoring expliqué
│   ├── detection.py          # 6. Profils A-F et opportunités
│   ├── backtest.py           # 7. Backtest point-in-time
│   ├── alerts.py             # 9. Alertes (in-app, e-mail, webhook)
│   ├── watchlist.py          # 10. Watchlist et conviction
│   ├── historical.py         # Gagnants vs échecs, ressemblance
│   ├── llm.py                # Analyse stratégique par IA (optionnelle)
│   ├── pipeline.py           # Orchestration « un clic »
│   └── storage.py            # SQLite local (data/scanner.db)
└── tests/                    # tests unitaires et d'intégration
```

## 8. Résultats mesurés (exécution réelle, 28/11/2026)

**Analyse en direct** : 5 819 sociétés cotées aux États-Unis recensées, 4 359 pré-sélectionnées, **3 304 analysées**
au-dessus de 300 M$ (S&P 500, Nasdaq-100 et 22 valeurs internationales inclus). 342 opportunités sont détectées.
Profils : A 158, B 85, C 199, D 58, E 287, F 79. Une analyse complète prend environ 50 minutes au premier lancement,
environ 10 minutes ensuite.

**Backtest point-in-time 2012-2025** (20 meilleurs scores, rebalancement annuel en avril, capitalisation ≥ 1 Md$) :

| | Rendement annualisé | Drawdown max |
|---|---|---|
| Scanner (meilleurs scores) | 10,2 % | 34,4 % |
| Scanner (profil F uniquement) | 11,5 % | 36,1 % |
| Nasdaq-100 (QQQ) | 17,5 % | 32,6 % |
| S&P 500 (SPY) | 13,7 % | 23,9 % |
| MSCI World (indice prix) | 9,1 % | 26,4 % |

Sur les 100 lignes évaluables à 10 ans, 61 ont réalisé au moins x2, 26 au moins x5 et 12 au moins x10. 37 % ont battu
le S&P 500. La couverture de l'univers historique va de 47 % (2011) à 81 % (2023).

**Investissement programmé** (`python run_scan.py simulate --amount 1000 --top 10 --start 2015`) : chaque mois d'avril
de 2015 à 2025, 1 000 € répartis sur les 10 premiers du scanner, **conservés jusqu'au 28/11/2026**, en euros :

| | Investi | Valeur | Rendement annuel (TRI) |
|---|---|---|---|
| Scanner, top 10 | 11 000 € | 66 948 € | 26,2 % |
| Scanner, top 20 | 11 000 € | 52 740 € | 22,8 % |
| Nasdaq-100 | 11 000 € | 38 562 € | 18,3 % |
| S&P 500 | 11 000 € | 29 578 € | 14,5 % |
| MSCI World | 11 000 € | 23 055 € | 10,9 % |

L'écart avec le backtest « rebalancé » vient de la conservation : revendre chaque année coupe les gagnants, alors que
les conserver laisse courir les multiplicateurs. Ce résultat dépend fortement de Nvidia : 200 € investis (2015 et 2017)
valent environ 29 000 €. Sans Nvidia, le top 10 fait x3,5, comme le Nasdaq-100. Les sélections 2015-2019 ont été
excellentes. Celles de 2020-2025 font **moins bien** que les indices (x1,7 contre x1,9 pour le S&P 500). Le biais du
survivant, c'est-à-dire les sociétés radiées absentes de la base, gonfle aussi un peu ces chiffres.

**Stratégie « satellites »** (`python run_scan.py strategy`, puis `python run_scan.py satellites`) : sociétés de plus de
10 Md$ à la date d'achat, 5 000 €/an sur les 10 premières, conservées. Résultats :

| Test (version simple, sans filtre) | Stratégie | Nasdaq-100 | S&P 500 | MSCI World |
|---|---|---|---|---|
| Avril 2012-2026 (75 000 € versés) | 518 200 € (22,7 %/an) | 372 300 € | 256 500 € | 179 200 € |
| Octobre 2012-2026 (autre mois) | 488 600 € (23,2 %/an) | 339 300 € | 240 000 € | 171 300 € |
| Sans Nvidia (remplacée par la suivante) | 331 800 € (17,7 %/an) | 372 300 € | 256 500 € | 179 200 € |
| Sans Nvidia, Microsoft, Micron, Lam Research | 256 100 € (14,8 %/an) | 372 300 € | 256 500 € | 179 200 € |
| Vérification 2019-2026, version simple | 21 %/an | 18 %/an | 16 %/an | 13 %/an |
| Vérification 2019-2026, règles choisies sur 2012-2018 (filtre de tendance) | 13 %/an | 18 %/an | 16 %/an | 13 %/an |

Ce que ça montre : les filtres de tendance et le plafond par secteur, choisis sur 2012-2018, ont **fait moins bien**
ensuite. La règle de vente sur déclin structurel n'a rien changé (26 ventes, effet nul). La version simple est donc
retenue par défaut. Sans Nvidia, la stratégie fait un peu moins bien que le Nasdaq-100.

**Test massif** (`python run_scan.py grid`) : 4 820 configurations. Paramètres testés : capitalisation (1 à 50 Md$),
nombre de sociétés (5 à 30), 9 critères de classement, filtres de profil, 4 filtres de tendance, plafond par secteur,
exclusion du secteur financier ou de la Chine, durée de détention. Chaque configuration est jugée sur 2012-2018, sur
2019-2026 et avec un départ en octobre, toujours contre le Nasdaq-100 avec les mêmes versements.
* 16 % seulement des configurations battent le Nasdaq sur les trois tests.
* Le classement par **potentiel** est nettement le plus robuste (22 % de configurations robustes, contre 1 à 5 % pour
  les autres critères), surtout avec des sociétés de 5 à 10 Md$ et plus.
* Sans effet : l'exclusion de la Chine ou du secteur financier, la vente sur déclin structurel.
* Effet négatif : le plafond par secteur, la revente au bout de 5 ans, les filtres de tendance.
* **Biais important** : le score de potentiel inclut les thèmes séculaires (IA, semi-conducteurs…), définis en 2026.
  Une fois ces thèmes neutralisés, le classement par potentiel ne fait plus qu'environ 18 %/an, à peu près comme le
  Nasdaq-100 (19 %). L'avantage de la stratégie dépend donc surtout de **bien choisir les thèmes d'avenir** : c'est le
  paramètre où ta conviction compte (section `themes` de config.yaml).

**Ce qu'il faut en retenir** : utilisé comme stratégie mécanique (acheter les 20 premiers à poids égal), le scanner
**n'a pas battu les indices** sur cette période dominée par quelques méga-capitalisations. Il trouve des
multiplicateurs (x5, x10), mais la sélection aveugle en contient trop peu. C'est un **outil de présélection et
d'explication** : il réduit des milliers de sociétés à quelques dizaines à étudier et dit pourquoi. La décision
reste la vôtre.

**Cas Nvidia** : en avril 2015, Nvidia était **8e sur 1 028** (profil A, 2e de ce profil), avec un P/S de 2,3, une
croissance implicite d'environ 0 %, une trésorerie nette et 29 % du CA en R&D. Elle était dans les 20 sélectionnées
en 2012, 2013, 2015, 2017, 2019 et 2025.

**Cas AMD** (`python run_scan.py rank AMD 2015 2016 2017 --semiannual`) :

| Date | Rang (score global) | Profil F | Rang dans le profil F | Diagnostic |
|---|---|---|---|---|
| avril 2015 | 991 / 1 028 | non (CA +4 %, encore en baisse sur 3 ans) | — | détresse financière |
| avril 2016 | 1 000 / 1 013 | non (CA −28 %) | — | détresse financière |
| avril 2017 | 982 / 1 095 | **oui** | 13 / 15 | données au sommet (2000) insuffisantes |
| octobre 2017 | 1 028 / 1 145 | **oui** | 16 / 22 | données au sommet (2000) insuffisantes |
| avril 2018 | 445 / 1 252 | oui | 6 / 33 | données au sommet (2000) insuffisantes |

Le scanner **n'aurait pas sélectionné AMD** en 2015 ni en 2017. En 2015-2016, AMD était en quasi-détresse : pertes,
dette, ROIC à −30 %. Le score global la pénalise, à juste titre du point de vue du risque. Le profil F la repère dès
que le CA repart (avril 2017), mais après la hausse de 2016 (x6) sa valorisation n'était plus basse, et le score de
retournement la classe dans le bas du profil. Avertissement : le critère « R&D maintenue » a été précisé (R&D qui
repart à la hausse ≥ +5 % malgré des coupes passées) après avoir examiné AMD. Ce réglage n'est donc pas indépendant de
ce cas.

**Gagnants vs échecs** (`python run_scan.py study`) : avant leur envolée, les gagnants avaient un P/S médian de 2,3 contre
13,6 pour les échecs, un ROIC médian de 54 % contre 20 % et une R&D de 13 % du CA contre 7 %. Les échecs étaient
valorisés pour une croissance implicite très élevée. C'est le signal que le scanner pénalise.

## 7. Limites à connaître
* Les comptes des sociétés non américaines sans dépôt SEC viennent de Yahoo et ne couvrent que 4-5 ans : leur
  historique de valorisation et le backtest sont limités.
* La part de marché, la dépendance aux clients et les risques réglementaires détaillés n'existent pas dans les données
  gratuites. L'outil les approche par des indicateurs (rang dans l'industrie, risque sectoriel) et, en option, par
  l'analyse IA.
* La classification sectorielle est l'actuelle (léger biais dans le backtest).
* Yahoo Finance est une source non officielle qui peut limiter ses accès. Le scanner gère les échecs, et il suffit de
  relancer : seules les données manquantes sont retéléchargées.

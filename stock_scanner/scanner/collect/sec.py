"""Fondamentaux depuis SEC EDGAR (XBRL « companyfacts »).

Avantage décisif pour le backtesting : chaque valeur comptable est accompagnée
de sa date de dépôt (« filed »). On peut donc reconstituer exactement ce qui
était connu à une date donnée, sans biais d'anticipation.

On ne conserve que les concepts utiles, sous forme compacte :
  {nom_standard: [[start, end, val, form, filed, fp, unit], ...]}
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

from ..storage import Storage
from .http import HttpClient

log = logging.getLogger("scanner.sec")

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

# nom standard -> liste ordonnée (priorité) de (taxonomie, concept)
CONCEPTS: dict[str, list[tuple[str, str]]] = {
    "revenue": [
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        ("us-gaap", "Revenues"),
        ("us-gaap", "SalesRevenueNet"),
        ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
        ("us-gaap", "SalesRevenueGoodsNet"),
        ("us-gaap", "SalesRevenueServicesNet"),
        ("us-gaap", "RevenuesNetOfInterestExpense"),
        ("us-gaap", "TotalRevenuesAndOtherIncome"),
        ("ifrs-full", "Revenue"),
        ("ifrs-full", "RevenueFromContractsWithCustomers"),
    ],
    "cost_of_revenue": [
        ("us-gaap", "CostOfRevenue"),
        ("us-gaap", "CostOfGoodsAndServicesSold"),
        ("us-gaap", "CostOfGoodsSold"),
        ("us-gaap", "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"),
        ("ifrs-full", "CostOfSales"),
    ],
    "gross_profit": [("us-gaap", "GrossProfit"), ("ifrs-full", "GrossProfit")],
    "operating_income": [
        ("us-gaap", "OperatingIncomeLoss"),
        ("ifrs-full", "ProfitLossFromOperatingActivities"),
    ],
    "net_income": [
        ("us-gaap", "NetIncomeLoss"),
        ("us-gaap", "NetIncomeLossAvailableToCommonStockholdersBasic"),
        ("us-gaap", "ProfitLoss"),
        ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"),
        ("ifrs-full", "ProfitLoss"),
    ],
    "pretax_income": [
        ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
        ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
        ("ifrs-full", "ProfitLossBeforeTax"),
    ],
    "income_tax": [("us-gaap", "IncomeTaxExpenseBenefit"), ("ifrs-full", "IncomeTaxExpenseContinuingOperations")],
    "eps_diluted": [("us-gaap", "EarningsPerShareDiluted"), ("us-gaap", "EarningsPerShareBasicAndDiluted"),
                    ("ifrs-full", "DilutedEarningsLossPerShare")],
    "rnd": [("us-gaap", "ResearchAndDevelopmentExpense"),
            ("us-gaap", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
            ("ifrs-full", "ResearchAndDevelopmentExpense")],
    "interest_expense": [("us-gaap", "InterestExpense"), ("us-gaap", "InterestExpenseNonoperating"),
                         ("us-gaap", "InterestExpenseDebt"), ("ifrs-full", "FinanceCosts")],
    "dna": [("us-gaap", "DepreciationDepletionAndAmortization"), ("us-gaap", "DepreciationAndAmortization"),
            ("us-gaap", "DepreciationAmortizationAndAccretionNet"), ("us-gaap", "Depreciation"),
            ("ifrs-full", "DepreciationAndAmortisationExpense")],
    "ocf": [("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
            ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
            ("ifrs-full", "CashFlowsFromUsedInOperatingActivities")],
    "capex": [("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
              ("us-gaap", "PaymentsToAcquireProductiveAssets"),
              ("ifrs-full", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
              ("ifrs-full", "PurchaseOfPropertyPlantAndEquipment")],
    "sbc": [("us-gaap", "ShareBasedCompensation"), ("us-gaap", "AllocatedShareBasedCompensationExpense")],
    "dividends_paid": [("us-gaap", "PaymentsOfDividends"), ("us-gaap", "PaymentsOfDividendsCommonStock"),
                       ("ifrs-full", "DividendsPaidClassifiedAsFinancingActivities")],
    "buybacks": [("us-gaap", "PaymentsForRepurchaseOfCommonStock")],
    # --- bilan (valeurs instantanées)
    "cash": [("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
             ("us-gaap", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
             ("us-gaap", "Cash"), ("ifrs-full", "CashAndCashEquivalents")],
    "short_investments": [("us-gaap", "ShortTermInvestments"), ("us-gaap", "MarketableSecuritiesCurrent"),
                          ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
                          ("us-gaap", "AvailableForSaleSecuritiesCurrent"),
                          ("ifrs-full", "CurrentInvestments")],
    "lt_debt_total": [("us-gaap", "LongTermDebt"), ("us-gaap", "DebtLongtermAndShorttermCombinedAmount"),
                      ("us-gaap", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")],
    "lt_debt_noncurrent": [("us-gaap", "LongTermDebtNoncurrent"),
                           ("us-gaap", "LongTermDebtAndCapitalLeaseObligations"),
                           ("ifrs-full", "NoncurrentBorrowings"), ("ifrs-full", "LongtermBorrowings")],
    "lt_debt_current": [("us-gaap", "LongTermDebtCurrent"), ("us-gaap", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
                        ("ifrs-full", "CurrentBorrowings"),
                        ("ifrs-full", "CurrentPortionOfLongtermBorrowings")],
    "st_debt": [("us-gaap", "ShortTermBorrowings"), ("us-gaap", "CommercialPaper"), ("us-gaap", "DebtCurrent")],
    "equity": [("us-gaap", "StockholdersEquity"),
               ("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
               ("ifrs-full", "EquityAttributableToOwnersOfParent"), ("ifrs-full", "Equity")],
    "assets": [("us-gaap", "Assets"), ("ifrs-full", "Assets")],
    "liabilities": [("us-gaap", "Liabilities"), ("ifrs-full", "Liabilities")],
    "current_assets": [("us-gaap", "AssetsCurrent"), ("ifrs-full", "CurrentAssets")],
    "current_liabilities": [("us-gaap", "LiabilitiesCurrent"), ("ifrs-full", "CurrentLiabilities")],
    "goodwill": [("us-gaap", "Goodwill"), ("ifrs-full", "Goodwill")],
    "shares_out": [("dei", "EntityCommonStockSharesOutstanding"),
                   ("us-gaap", "CommonStockSharesOutstanding")],
    "shares_diluted": [("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
                       ("us-gaap", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"),
                       ("ifrs-full", "WeightedAverageShares"),
                       ("ifrs-full", "AdjustedWeightedAverageShares")],
}

INSTANT_CONCEPTS = {
    "cash", "short_investments", "lt_debt_total", "lt_debt_noncurrent", "lt_debt_current", "st_debt",
    "equity", "assets", "liabilities", "current_assets", "current_liabilities", "goodwill", "shares_out",
}
PER_SHARE_CONCEPTS = {"eps_diluted"}
SHARE_CONCEPTS = {"shares_out", "shares_diluted"}
ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A", "10-KT"}
VALID_FORMS = ANNUAL_FORMS | {"10-Q", "10-Q/A", "6-K", "8-K"}


def _pick_unit(units: dict, std_name: str) -> tuple[str, list] | None:
    if std_name in SHARE_CONCEPTS:
        for u in ("shares",):
            if u in units:
                return u, units[u]
        return None
    if std_name in PER_SHARE_CONCEPTS:
        for u, v in units.items():
            if "/shares" in u:
                return u, v
        return None
    if "USD" in units:
        return "USD", units["USD"]
    # Devise étrangère : la plus fournie (3 lettres majuscules)
    cands = [(u, v) for u, v in units.items() if len(u) == 3 and u.isalpha() and u.isupper()]
    if cands:
        return max(cands, key=lambda x: len(x[1]))
    return None


def compact_companyfacts(raw: dict) -> dict:
    """Extrait les concepts utiles. Les concepts de même nom standard sont
    conservés séparément (avec leur priorité) pour fusion ultérieure."""
    facts = raw.get("facts", {})
    out: dict[str, list] = {}
    currency_votes: dict[str, int] = {}
    for std, cands in CONCEPTS.items():
        rows = []
        for prio, (tax, concept) in enumerate(cands):
            node = facts.get(tax, {}).get(concept)
            if not node:
                continue
            picked = _pick_unit(node.get("units", {}), std)
            if not picked:
                continue
            unit, items = picked
            if std not in SHARE_CONCEPTS and std not in PER_SHARE_CONCEPTS:
                currency_votes[unit] = currency_votes.get(unit, 0) + len(items)
            for it in items:
                form = it.get("form", "")
                if form not in VALID_FORMS:
                    continue
                rows.append([it.get("start"), it.get("end"), it.get("val"), form, it.get("filed"),
                             it.get("fp"), unit, prio])
        if rows:
            out[std] = rows
    currency = max(currency_votes, key=currency_votes.get) if currency_votes else "USD"
    return {"entity": raw.get("entityName"), "currency": currency, "facts": out}


def fetch_companyfacts(http: HttpClient, cik: int) -> dict | None:
    raw = http.get_json(COMPANYFACTS_URL.format(cik=int(cik)))
    if not raw:
        return None
    return compact_companyfacts(raw)


def update_fundamentals(store: Storage, http: HttpClient, ciks: list[int], refresh_days: float = 30,
                        threads: int = 4, progress=None, force: bool = False) -> dict[str, int]:
    meta = store.fundamentals_meta().set_index("key") if not force else None
    cutoff = datetime.now(timezone.utc) - timedelta(days=refresh_days)
    todo = []
    for cik in ciks:
        key = f"CIK{int(cik):010d}"
        if meta is not None and key in meta.index:
            try:
                if datetime.fromisoformat(meta.loc[key, "fetched_at"]) > cutoff:
                    continue
            except (TypeError, ValueError):
                pass
        todo.append(int(cik))
    stats = {"requested": len(ciks), "downloaded": 0, "missing": 0, "skipped": len(ciks) - len(todo)}
    done = 0
    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = {ex.submit(fetch_companyfacts, http, cik): cik for cik in todo}
        for fut in as_completed(futs):
            cik = futs[fut]
            done += 1
            try:
                payload = fut.result()
            except Exception as exc:  # noqa: BLE001
                log.warning("CIK %s : erreur %s", cik, exc)
                payload = None
            if payload and payload["facts"]:
                store.save_fundamentals(f"CIK{cik:010d}", payload, payload["currency"])
                stats["downloaded"] += 1
            else:
                stats["missing"] += 1
            if progress and (done % 25 == 0 or done == len(todo)):
                progress(done, len(todo), f"Comptes SEC : {stats['downloaded']} téléchargés")
    log.info("Fondamentaux SEC : %s", stats)
    return stats

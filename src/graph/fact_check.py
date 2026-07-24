"""
Automatic fact-checker — v4.0.1 structured verification.

Reads from DimensionAnalysis.key_metrics (explicit field/value pairs
declared by the LLM) and compares against source data.  No regex needed —
the LLM tells us exactly which field each number belongs to.
"""
from __future__ import annotations

from src.models.working_memory import FactCheckClaim, FactCheckReport, WorkingMemory


# Maps field names (as they appear in key_metrics[].field) to WorkingMemory paths
_FIELD_TO_PATH: dict[str, str] = {
    # Growth
    "revenue": "core.revenue",
    "revenue_yoy": "core.revenue_yoy",
    "net_profit": "core.net_profit",
    "net_profit_yoy": "core.net_profit_yoy",
    # Profitability
    "gross_margin": "core.gross_margin",
    "net_margin": "core.net_margin",
    "roe": "core.roe",
    "roa": "key_ratios.roa",
    "operating_cash_flow": "core.operating_cash_flow",
    # Financial health
    "debt_ratio": "core.debt_ratio",
    "current_ratio": "core.current_ratio",
    "quick_ratio": "key_ratios.quick_ratio",
    "free_cash_flow": "cash_flow.free_cash_flow",
    # Operational efficiency
    "asset_turnover": "key_ratios.asset_turnover",
    "inventory_turnover": "key_ratios.inventory_turnover",
    # Valuation
    "pe_ratio": "core.pe_ratio",
    "eps": "core.eps",
    "bvps": "key_ratios.bvps",
}


def _safe_float(v) -> float | None:
    """Convert to float, handling strings like "15.6%", "1,234.5", "N/A"."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        cleaned = str(v).replace(",", "").replace("%", "").strip()
        return float(cleaned)
    except (ValueError, TypeError):
        return None


def auto_fact_check(wm: WorkingMemory) -> FactCheckReport:
    """
    Verify every entry in dimension_results[*].key_metrics against source data.
    No regex — reads structured field/value pairs directly from LLM output.
    """
    from src.graph.agents import _build_source_data_map
    source = _build_source_data_map(wm)
    all_claims: list[FactCheckClaim] = []

    for dim_name, da in wm.dimension_results.items():
        if dim_name.startswith("_"):
            continue

        for km in da.key_metrics:
            field_name = km.get("field", "")
            claimed_val = km.get("value")
            metric_name = km.get("name", field_name)

            if not field_name or claimed_val is None:
                continue

            c_val = _safe_float(claimed_val)
            if c_val is None:
                continue

            field_path = _FIELD_TO_PATH.get(field_name)
            if not field_path:
                all_claims.append(FactCheckClaim(
                    dimension=dim_name,
                    claim_text=f"{metric_name}={claimed_val}",
                    claimed_value=c_val,
                    field_path=field_name,
                    status="unverifiable",
                ))
                continue

            actual = (
                source.get(f"extracted_data.{field_path}")
                or source.get(field_path)
            )

            if actual is None:
                all_claims.append(FactCheckClaim(
                    dimension=dim_name,
                    claim_text=f"{metric_name}={claimed_val}",
                    claimed_value=c_val,
                    field_path=field_path,
                    status="unverifiable",
                ))
                continue

            # Normalize: ratios stored as decimals (0.33), LLM may say "32.5" (pct)
            compare_val = actual
            if abs(actual) < 1 and c_val > 1:
                compare_val = actual * 100

            rel_err = abs(c_val - compare_val) / max(abs(compare_val), 1e-9)
            status = "verified" if rel_err <= 0.05 else "mismatch"

            all_claims.append(FactCheckClaim(
                dimension=dim_name,
                claim_text=f"{metric_name}={c_val}",
                claimed_value=c_val,
                actual_value=actual,
                field_path=field_path,
                status=status,
                relative_error=rel_err,
            ))

    verified = sum(1 for c in all_claims if c.status == "verified")
    mismatch = sum(1 for c in all_claims if c.status == "mismatch")
    unverifiable = sum(1 for c in all_claims if c.status == "unverifiable")
    total = len(all_claims)

    return FactCheckReport(
        claims=all_claims,
        total_claims=total,
        verified_count=verified,
        mismatch_count=mismatch,
        unverifiable_count=unverifiable,
        accuracy_pct=verified / total if total > 0 else 0.0,
    )

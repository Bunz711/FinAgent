"""
Prompts package — v4.0.1 five-dimension analysis prompts.
"""
from src.prompts.growth import GROWTH_SYSTEM_PROMPT, GROWTH_USER_TEMPLATE
from src.prompts.profitability import PROFITABILITY_SYSTEM_PROMPT, PROFITABILITY_USER_TEMPLATE
from src.prompts.financial_health import FINANCIAL_HEALTH_SYSTEM_PROMPT, FINANCIAL_HEALTH_USER_TEMPLATE
from src.prompts.operational_efficiency import OPERATIONAL_EFFICIENCY_SYSTEM_PROMPT, OPERATIONAL_EFFICIENCY_USER_TEMPLATE
from src.prompts.valuation import VALUATION_SYSTEM_PROMPT, VALUATION_USER_TEMPLATE
from src.prompts.synthesis import SYNTHESIS_SYSTEM_PROMPT, SYNTHESIS_USER_TEMPLATE
from src.prompts.extractor import EXTRACTOR_SYSTEM_PROMPT, EXTRACTOR_USER_TEMPLATE

# Dimension prompt registry: dimension_name -> (system_prompt, user_template)
DIMENSION_PROMPTS = {
    "growth": (GROWTH_SYSTEM_PROMPT, GROWTH_USER_TEMPLATE),
    "profitability": (PROFITABILITY_SYSTEM_PROMPT, PROFITABILITY_USER_TEMPLATE),
    "financial_health": (FINANCIAL_HEALTH_SYSTEM_PROMPT, FINANCIAL_HEALTH_USER_TEMPLATE),
    "operational_efficiency": (OPERATIONAL_EFFICIENCY_SYSTEM_PROMPT, OPERATIONAL_EFFICIENCY_USER_TEMPLATE),
    "valuation": (VALUATION_SYSTEM_PROMPT, VALUATION_USER_TEMPLATE),
}

from app.providers import PROVIDER_REGIONS
from app.config import settings


FINANCIAL_DATA_PROVIDERS = frozenset({"mono", "plaid"})


def _provider_is_ready(provider: str) -> bool:
    if provider == "mono":
        return all((
            settings.MONO_ENABLED,
            settings.MONO_SECRET_KEY,
            settings.MONO_PUBLIC_KEY,
            settings.MONO_WEBHOOK_SECRET,
            settings.BANK_TOKEN_ENCRYPTION_KEY,
        ))
    if provider == "plaid":
        return all((
            settings.PLAID_CLIENT_ID,
            settings.PLAID_SECRET,
            settings.PLAID_ENV == "production",
            settings.BANK_TOKEN_ENCRYPTION_KEY,
        ))
    return False


def financial_data_providers_for_country(country_code: str | None) -> list[str]:
    code = (country_code or "").upper()
    return [
        provider
        for provider in PROVIDER_REGIONS.get(code, [])
        if provider in FINANCIAL_DATA_PROVIDERS and _provider_is_ready(provider)
    ]


def supports_financial_data(country_code: str | None) -> bool:
    return bool(financial_data_providers_for_country(country_code))


def financial_data_supported_country_codes() -> set[str]:
    return {
        code
        for code, providers in PROVIDER_REGIONS.items()
        if any(provider in FINANCIAL_DATA_PROVIDERS and _provider_is_ready(provider) for provider in providers)
    }

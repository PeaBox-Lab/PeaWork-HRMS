"""Region packs for the IMF October 2026 top-10 nominal economies.

Figures are deliberately explicit and centralised so they can be overridden by
customer-specific configuration.  They are simplified statutory defaults, not
legal advice: state/province, sector, collective agreement and local variations
are called out in ``statutory_notes``.
"""

from __future__ import annotations

from decimal import Decimal

from .models import (
    HolidayRule,
    LeaveRule,
    RegionPack,
    SocialContribution,
    TaxBracket,
)


def d(value: str) -> Decimal:
    return Decimal(value)


US = RegionPack(
    code="US",
    name="United States",
    gdp_rank_2026=1,
    gdp_usd_billions_2026=d("32642"),
    currency="USD",
    timezone="America/New_York",
    locale="en-US",
    week_start=6,
    payroll_frequency="semi_monthly",
    leave=LeaveRule(0),
    public_holiday_count=11,
    holidays=(
        HolidayRule("New Year's Day", 1, 1, observed=True),
        HolidayRule("Martin Luther King Jr. Day", 1, weekday=0, nth=3),
        HolidayRule("Independence Day", 7, 4, observed=True),
        HolidayRule("Labor Day", 9, weekday=0, nth=1),
        HolidayRule("Thanksgiving Day", 11, weekday=3, nth=4),
        HolidayRule("Christmas Day", 12, 25, observed=True),
    ),
    tax_brackets=(
        TaxBracket(d("11925"), d("0.10")),
        TaxBracket(d("48475"), d("0.12")),
        TaxBracket(d("103350"), d("0.22")),
        TaxBracket(d("197300"), d("0.24")),
        TaxBracket(d("250525"), d("0.32")),
        TaxBracket(d("626350"), d("0.35")),
        TaxBracket(None, d("0.37")),
    ),
    social_contributions=(
        SocialContribution("Social Security", d("0.062"), d("0.062"), d("184500")),
        SocialContribution("Medicare", d("0.0145"), d("0.0145")),
    ),
    tax_note="Federal brackets only; state, local and additional Medicare taxes are not included.",
    statutory_notes=(
        "No federal statutory paid vacation; employer policy and state law govern PTO.",
        "Federal holidays are 11; many employers add floating or company holidays.",
    ),
)

CHINA = RegionPack(
    code="CN",
    name="China",
    gdp_rank_2026=2,
    gdp_usd_billions_2026=d("21546"),
    currency="CNY",
    timezone="Asia/Shanghai",
    locale="zh-CN",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(
        5,
        by_tenure=((0, 5), (10, 10), (20, 15)),
    ),
    public_holiday_count=13,
    holidays=(
        HolidayRule("New Year's Day", 1, 1),
        HolidayRule("Labour Day", 5, 1),
        HolidayRule("National Day", 10, 1),
        HolidayRule("National Day (day 2)", 10, 2),
        HolidayRule("National Day (day 3)", 10, 3),
    ),
    tax_brackets=(
        TaxBracket(d("36000"), d("0.03")),
        TaxBracket(d("144000"), d("0.10")),
        TaxBracket(d("300000"), d("0.20")),
        TaxBracket(d("420000"), d("0.25")),
        TaxBracket(d("660000"), d("0.30")),
        TaxBracket(d("960000"), d("0.35")),
        TaxBracket(None, d("0.45")),
    ),
    social_contributions=(
        SocialContribution("Pension", d("0.08"), d("0.16")),
        SocialContribution("Medical insurance", d("0.02"), d("0.095")),
        SocialContribution("Unemployment", d("0.005"), d("0.007")),
        SocialContribution("Housing fund", d("0.07"), d("0.07")),
    ),
    tax_note="Annual comprehensive income tax brackets; special deductions are not modelled.",
    statutory_notes=(
        "Spring Festival, Qingming, Dragon Boat and Mid-Autumn dates follow the lunar calendar.",
        "Social insurance and housing-fund rates vary by city.",
    ),
)

GERMANY = RegionPack(
    code="DE",
    name="Germany",
    gdp_rank_2026=3,
    gdp_usd_billions_2026=d("5471"),
    currency="EUR",
    timezone="Europe/Berlin",
    locale="de-DE",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(20),
    public_holiday_count=10,
    holidays=(
        HolidayRule("New Year's Day", 1, 1),
        HolidayRule("Good Friday", easter_offset=-2),
        HolidayRule("Easter Monday", easter_offset=1),
        HolidayRule("Labour Day", 5, 1),
        HolidayRule("German Unity Day", 10, 3),
        HolidayRule("Christmas Day", 12, 25),
        HolidayRule("Boxing Day", 12, 26),
    ),
    tax_brackets=(
        TaxBracket(d("12096"), d("0.00")),
        TaxBracket(d("17443"), d("0.14")),
        TaxBracket(d("66760"), d("0.24")),
        TaxBracket(d("277825"), d("0.42")),
        TaxBracket(None, d("0.45")),
    ),
    social_contributions=(
        SocialContribution("Pension insurance", d("0.093"), d("0.093")),
        SocialContribution("Health insurance", d("0.073"), d("0.073")),
        SocialContribution("Long-term care", d("0.036"), d("0.036")),
        SocialContribution("Unemployment", d("0.013"), d("0.013")),
    ),
    tax_note="Basic annual income-tax tariff; church tax and solidarity surcharge are excluded.",
    statutory_notes=(
        "20 days is the statutory minimum for a five-day week; 24 days applies to a six-day week.",
        "Public holidays vary by federal state (9–13 days).",
    ),
)

JAPAN = RegionPack(
    code="JP",
    name="Japan",
    gdp_rank_2026=4,
    gdp_usd_billions_2026=d("4342"),
    currency="JPY",
    timezone="Asia/Tokyo",
    locale="ja-JP",
    week_start=6,
    payroll_frequency="monthly",
    leave=LeaveRule(10, by_tenure=((0, 10), (7, 20))),
    public_holiday_count=16,
    holidays=(
        HolidayRule("New Year's Day", 1, 1),
        HolidayRule("Coming of Age Day", 1, weekday=0, nth=2),
        HolidayRule("National Foundation Day", 2, 11),
        HolidayRule("Emperor's Birthday", 2, 23),
        HolidayRule("Showa Day", 4, 29),
        HolidayRule("Constitution Memorial Day", 5, 3),
        HolidayRule("Greenery Day", 5, 4),
        HolidayRule("Children's Day", 5, 5),
        HolidayRule("Culture Day", 11, 3),
        HolidayRule("Labour Thanksgiving Day", 11, 23),
    ),
    tax_brackets=(
        TaxBracket(d("1950000"), d("0.05")),
        TaxBracket(d("3300000"), d("0.10")),
        TaxBracket(d("6950000"), d("0.20")),
        TaxBracket(d("9000000"), d("0.23")),
        TaxBracket(d("18000000"), d("0.33")),
        TaxBracket(d("40000000"), d("0.40")),
        TaxBracket(None, d("0.45")),
    ),
    social_contributions=(
        SocialContribution("Health insurance", d("0.05"), d("0.05")),
        SocialContribution("Employees' pension", d("0.0915"), d("0.0915")),
        SocialContribution("Employment insurance", d("0.006"), d("0.0095")),
        SocialContribution("Long-term care (40+)", d("0.0045"), d("0.0045")),
    ),
    tax_note="National income tax brackets; ~10% local residence tax is not included.",
    statutory_notes=(
        "Annual leave rises from 10 to 20 days after 6.5 years of continuous service.",
        "Vernal/Autumn Equinox days are astronomical and are generated separately by payroll config.",
    ),
)

UK = RegionPack(
    code="GB",
    name="United Kingdom",
    gdp_rank_2026=5,
    gdp_usd_billions_2026=d("4268"),
    currency="GBP",
    timezone="Europe/London",
    locale="en-GB",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(28),
    public_holiday_count=8,
    holidays=(
        HolidayRule("New Year's Day", 1, 1, observed=True),
        HolidayRule("Good Friday", easter_offset=-2),
        HolidayRule("Easter Monday", easter_offset=1),
        HolidayRule("Early May Bank Holiday", 5, weekday=0, nth=1),
        HolidayRule("Spring Bank Holiday", 5, weekday=0, nth=-1),
        HolidayRule("Summer Bank Holiday", 8, weekday=0, nth=-1),
        HolidayRule("Christmas Day", 12, 25, observed=True),
        HolidayRule("Boxing Day", 12, 26, observed=True),
    ),
    tax_brackets=(
        TaxBracket(d("12570"), d("0.00")),
        TaxBracket(d("50270"), d("0.20")),
        TaxBracket(d("125140"), d("0.40")),
        TaxBracket(None, d("0.45")),
    ),
    social_contributions=(
        SocialContribution("National Insurance", d("0.08"), d("0.15")),
    ),
    tax_note="England/Wales/Northern Ireland PAYE bands; Scottish bands and allowances differ.",
    statutory_notes=(
        "28 days includes the eight bank holidays; bank holidays are England/Wales defaults.",
    ),
)

INDIA = RegionPack(
    code="IN",
    name="India",
    gdp_rank_2026=6,
    gdp_usd_billions_2026=d("4060"),
    currency="INR",
    timezone="Asia/Kolkata",
    locale="en-IN",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(12),
    public_holiday_count=17,
    holidays=(
        HolidayRule("Republic Day", 1, 26),
        HolidayRule("Independence Day", 8, 15),
        HolidayRule("Gandhi Jayanti", 10, 2),
        HolidayRule("Christmas Day", 12, 25),
    ),
    tax_brackets=(
        TaxBracket(d("400000"), d("0.00")),
        TaxBracket(d("800000"), d("0.05")),
        TaxBracket(d("1200000"), d("0.10")),
        TaxBracket(d("1600000"), d("0.15")),
        TaxBracket(d("2000000"), d("0.20")),
        TaxBracket(d("2400000"), d("0.25")),
        TaxBracket(None, d("0.30")),
    ),
    social_contributions=(
        SocialContribution("Provident Fund", d("0.12"), d("0.12"), d("180000")),
        SocialContribution("ESI", d("0.0075"), d("0.0325"), d("180000")),
    ),
    tax_note="New tax regime slabs; rebate under section 87A and old-regime option are not modelled.",
    statutory_notes=(
        "12 days earned leave is the common statutory floor (two days per month worked).",
        "Casual leave, sick leave, gratuity and state holidays are configured separately.",
    ),
)

FRANCE = RegionPack(
    code="FR",
    name="France",
    gdp_rank_2026=7,
    gdp_usd_billions_2026=d("3554"),
    currency="EUR",
    timezone="Europe/Paris",
    locale="fr-FR",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(25),
    public_holiday_count=11,
    holidays=(
        HolidayRule("New Year's Day", 1, 1),
        HolidayRule("Easter Monday", easter_offset=1),
        HolidayRule("Labour Day", 5, 1),
        HolidayRule("Victory in Europe Day", 5, 8),
        HolidayRule("Bastille Day", 7, 14),
        HolidayRule("Assumption Day", 8, 15),
        HolidayRule("All Saints' Day", 11, 1),
        HolidayRule("Armistice Day", 11, 11),
        HolidayRule("Christmas Day", 12, 25),
    ),
    tax_brackets=(
        TaxBracket(d("11497"), d("0.00")),
        TaxBracket(d("29315"), d("0.11")),
        TaxBracket(d("83823"), d("0.30")),
        TaxBracket(d("180294"), d("0.41")),
        TaxBracket(None, d("0.45")),
    ),
    social_contributions=(
        SocialContribution("CSG/CRDS (simplified)", d("0.092"), d("0.00")),
        SocialContribution("Employer social charges", d("0.00"), d("0.42")),
    ),
    tax_note="Metropolitan France income-tax brackets; CSG deductibility and sector rates vary.",
    statutory_notes=(
        "Alsace-Moselle observes two additional public holidays.",
        "Collective agreements frequently grant more than the 25-day statutory minimum.",
    ),
)

RUSSIA = RegionPack(
    code="RU",
    name="Russia",
    gdp_rank_2026=8,
    gdp_usd_billions_2026=d("2861"),
    currency="RUB",
    timezone="Europe/Moscow",
    locale="ru-RU",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(28, unit="calendar_days"),
    public_holiday_count=14,
    holidays=(
        HolidayRule("New Year Holiday", 1, 1),
        HolidayRule("New Year Holiday (day 2)", 1, 2),
        HolidayRule("New Year Holiday (day 3)", 1, 3),
        HolidayRule("New Year Holiday (day 4)", 1, 4),
        HolidayRule("New Year Holiday (day 5)", 1, 5),
        HolidayRule("Orthodox Christmas", 1, 7),
        HolidayRule("Defender of the Fatherland Day", 2, 23),
        HolidayRule("International Women's Day", 3, 8),
        HolidayRule("Labour Day", 5, 1),
        HolidayRule("Victory Day", 5, 9),
        HolidayRule("Russia Day", 6, 12),
        HolidayRule("Unity Day", 11, 4),
        HolidayRule("New Year's Eve", 12, 31),
    ),
    tax_brackets=(
        TaxBracket(d("2400000"), d("0.13")),
        TaxBracket(d("5000000"), d("0.15")),
        TaxBracket(d("20000000"), d("0.18")),
        TaxBracket(d("50000000"), d("0.20")),
        TaxBracket(None, d("0.22")),
    ),
    social_contributions=(
        SocialContribution("Unified social contribution", d("0.00"), d("0.304")),
    ),
    tax_note="Progressive personal income tax introduced in 2025; applied on cumulative annual income.",
    statutory_notes=(
        "Reduced social-contribution rates apply to certain sectors and income levels.",
        "Regional coefficients and northern allowances are configured per organisation.",
    ),
)

ITALY = RegionPack(
    code="IT",
    name="Italy",
    gdp_rank_2026=9,
    gdp_usd_billions_2026=d("2702"),
    currency="EUR",
    timezone="Europe/Rome",
    locale="it-IT",
    week_start=0,
    payroll_frequency="monthly",
    leave=LeaveRule(20),
    public_holiday_count=12,
    holidays=(
        HolidayRule("New Year's Day", 1, 1),
        HolidayRule("Epiphany", 1, 6),
        HolidayRule("Easter Monday", easter_offset=1),
        HolidayRule("Liberation Day", 4, 25),
        HolidayRule("Labour Day", 5, 1),
        HolidayRule("Republic Day", 6, 2),
        HolidayRule("Assumption Day", 8, 15),
        HolidayRule("All Saints' Day", 11, 1),
        HolidayRule("Immaculate Conception", 12, 8),
        HolidayRule("Christmas Day", 12, 25),
        HolidayRule("St. Stephen's Day", 12, 26),
    ),
    tax_brackets=(
        TaxBracket(d("28000"), d("0.23")),
        TaxBracket(d("50000"), d("0.35")),
        TaxBracket(None, d("0.43")),
    ),
    social_contributions=(
        SocialContribution("Social security", d("0.0919"), d("0.30")),
    ),
    tax_note="IRPEF national brackets; regional addizionali and municipal taxes are excluded.",
    statutory_notes=(
        "20 days is the statutory four-week minimum; collective agreements commonly grant 26–28 days.",
        "Thirteenth and fourteenth month pay are governed by the applicable national contract.",
    ),
)

BRAZIL = RegionPack(
    code="BR",
    name="Brazil",
    gdp_rank_2026=10,
    gdp_usd_billions_2026=d("2655"),
    currency="BRL",
    timezone="America/Sao_Paulo",
    locale="pt-BR",
    week_start=6,
    payroll_frequency="monthly",
    leave=LeaveRule(30, unit="calendar_days", bonus_rate=d("0.3333")),
    public_holiday_count=10,
    holidays=(
        HolidayRule("New Year's Day", 1, 1),
        HolidayRule("Tiradentes Day", 4, 21),
        HolidayRule("Labour Day", 5, 1),
        HolidayRule("Independence Day", 9, 7),
        HolidayRule("Our Lady of Aparecida", 10, 12),
        HolidayRule("All Souls' Day", 11, 2),
        HolidayRule("Republic Proclamation Day", 11, 15),
        HolidayRule("Christmas Day", 12, 25),
    ),
    tax_brackets=(
        TaxBracket(d("27900"), d("0.075")),
        TaxBracket(d("36900"), d("0.15")),
        TaxBracket(d("45900"), d("0.225")),
        TaxBracket(None, d("0.275")),
    ),
    social_contributions=(
        SocialContribution("INSS (simplified)", d("0.14"), d("0.20")),
        SocialContribution("FGTS", d("0.00"), d("0.08")),
    ),
    tax_note="Simplified annual IRPF brackets; the actual INSS contribution is progressive by salary band.",
    statutory_notes=(
        "30 calendar days of paid leave plus a one-third vacation bonus (abono constitucional).",
        "Carnival and Corpus Christi are movable holidays; states and municipalities add others.",
    ),
)

REGION_PACKS: tuple[RegionPack, ...] = (
    US,
    CHINA,
    GERMANY,
    JAPAN,
    UK,
    INDIA,
    FRANCE,
    RUSSIA,
    ITALY,
    BRAZIL,
)

REGION_CODES: tuple[str, ...] = tuple(pack.code for pack in REGION_PACKS)

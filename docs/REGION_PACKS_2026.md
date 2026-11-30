# Region packs — top 10 economies (2026)

PeaWork now ships configurable region packs for the ten largest economies by
**nominal GDP**, based on the October 2026 IMF outlook:

| Rank | Country | Code | Currency | Payroll frequency | Statutory leave | Public holidays |
|---:|---|---|---|---|---:|---:|
| 1 | United States | US | USD | semi-monthly | 0 (policy-based) | 11 |
| 2 | China | CN | CNY | monthly | 5 → 15 by tenure | 13 |
| 3 | Germany | DE | EUR | monthly | 20 working days | 10 (state-dependent) |
| 4 | Japan | JP | JPY | monthly | 10 → 20 by tenure | 16 |
| 5 | United Kingdom | GB | GBP | monthly | 28 days | 8 |
| 6 | India | IN | INR | monthly | 12 days | 17 (state-dependent) |
| 7 | France | FR | EUR | monthly | 25 days | 11 |
| 8 | Russia | RU | RUB | monthly | 28 calendar days | 14 |
| 9 | Italy | IT | EUR | monthly | 20 days | 12 |
| 10 | Brazil | BR | BRL | monthly | 30 calendar days + 1/3 bonus | 10 |

Canada falls just outside this ranking in the cited 2026 edition and is a
natural first addition when the pack catalogue is expanded.

## What a pack contains

Each pack is a typed, immutable `RegionPack` in `peawork/regions/packs.py`:

- currency, IANA timezone, locale, week-start and payroll frequency;
- `LeaveRule` with statutory days, tenure bands, unit and bonus rate;
- `HolidayRule` entries resolvable for any year (fixed dates, nth weekday,
  observed-weekend shifting, and Easter-based dates);
- simplified annual `TaxBracket` bands;
- `SocialContribution` employee/employer rates with optional ceilings;
- notes that call out state/province, sector and collective-agreement variation.

`peawork/regions/service.py` turns that data into usable output:

- `annual_leave_days(pack, years_of_service=...)`;
- `generate_public_holidays(pack, year=...)`;
- `payroll_components(pack, period_gross, periods_per_year=...)` — progressive
  annual tax, per-period employee/employer contributions, net pay and employer
  cost (all values `Decimal`, rounded half-up to cents);
- `region_summary(pack, year=...)` — serialisable detail.

## Applying a pack

A pack becomes operational data through an explicit admin action — nothing
changes automatically:

- **Admin → Settings → Region pack**: choose a country, optionally update the
  organisation's currency/timezone, and seed statutory leave plus two years of
  public holidays.
- `POST /api/v2/regions/{code}/apply` with JSON `{"year": 2026,
  "update_org": true}` (admin role required).

Application is idempotent: existing holiday dates are skipped, and the leave
update targets the `EL`/`AL` leave type. It is audited as a `region_pack` event.
Payroll tax bands are **not** written into `statutory_rule_versions`; reviewed
rules continue to win.

All ten codes are also present in `COUNTRY_PROFILES`, so employee country,
benefits eligibility, currency defaults and `/api/v1/metadata/countries` accept
them. CN/JP/RU/BR profiles are generated from their packs; GB/DE/FR/IT were
already registered and continue to use their existing metadata.

## Payroll engine coverage

Country payroll now selects an engine rather than sharing one calculator:

- `gb_paye`, `de_lohnsteuer` and the new `us_federal` engine use versioned
  statutory rules. The US engine covers federal withholding, FICA components,
  FUTA/SUTA and emits 941/940/W-2 filing descriptions.
- India keeps the established generic PF/ESI/PT/TDS path.
- CN, JP, FR, RU, IT and BR use `RegionPackEngine`: configured statutory rules
  win; otherwise the pack produces labelled preview lines with a warning.

See [`PAYROLL_ENGINES_2026.md`](PAYROLL_ENGINES_2026.md) for rule structures,
filings and limitations.

## User surfaces

- Web: `/regions` catalogue and `/regions/{code}` detail with a payroll/leave
  estimator (query string: `gross`, `years`, `year`).
- API: `GET /api/v2/regions`, `/api/v2/regions/{code}`,
  `/api/v2/regions/{code}/holidays`, `/api/v2/regions/{code}/leave`,
  `/api/v2/regions/{code}/payroll`. All require authentication.

## Important limitations

These packs are **opinionated defaults, not legal advice** and deliberately
omit: state/provincial and municipal taxes, social-security ceilings that vary
by scheme and year, lunar-calendar holidays (China), astronomical equinox
holidays (Japan), church tax and solidarity surcharge variations (Germany),
Scottish PAYE bands (UK), regional Italian addizionali, and collective
agreements. Organisation-level settings remain authoritative where configured.

## Sources

- Largest economies 2026: <https://worldatscale.com/economy/largest-economies-in-the-world-2026>
- Public holiday counts: <https://en.wikipedia.org/wiki/List_of_countries_by_number_of_public_holidays>
- Cross-country leave comparison: <https://trackingtime.co/leave-management-software/global-pto-guide.html>
